"""AVUI terminal probe — the backend capability negotiation report.

The capability showpiece of the example gallery: instead of trusting
environment folklore, the scene reads the backend's own negotiated
``CapabilityProfile`` (``backend.capabilities``, the immutable
``avui.caps/v1`` record of AVUI-BCK-006) and renders it as a
report. A ``Tabs`` view stack holds one two-column capability → value
table per group — input, output, color, text, geometry — and the
deterministic run walks every page through ``set_active_index``,
capturing one frame per page: the mounted pages keep their state while
only the active one paints (AVUI-LAY-011). A machine-readable
``key=value`` summary block follows the frames, one line per real
profile field plus the derived flags the negotiation ladder cares about
(``truecolor``, ``osc52``, ``pixel_mouse``, ``kitty_keyboard``);
the profile exposes no theme-query field, so none is reported.

The headless profile is fixed by construction — no environment hints,
no probes, an in-memory canvas that honestly advertises UTF-8, cursor
shape, and title support — so the report below is byte-identical on
every host regardless of ``TERM``/``NO_COLOR``/locale.

Run it:

    PYTHONPATH=python python examples/python/terminal_probe.py

The headless run is byte-deterministic (VirtualClock, fixed profile),
and its stdout is the golden fixture
``examples/fixtures/terminal-probe-frame.txt`` that the C++ twin
``./build/cpp/avui-example-terminal-probe`` compares itself against
byte-for-byte. Pass ``--live`` to negotiate the REAL terminal's
capabilities through ``AnsiVtBackend`` +
``make_posix_terminal_transport()`` and render the same report with
whatever the probes affirm; both stdin and stdout must be terminals.
"""

from __future__ import annotations

import argparse
import sys

from avui.backend import (
    ClipboardMode,
    ColorLevel,
    HeadlessBackend,
    HeadlessConfig,
    KeyboardProtocol,
    MouseMode,
)
from avui.core import Size
from avui.data import ColumnMeta, MergePolicy, TableModel
from avui.layout import DockEdge, LayoutEngine, LayoutEngineConfig, Length
from avui.render import FramePipeline
from avui.runtime import Application, VirtualClock
from avui.widget import WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    Dock,
    Frame,
    Label,
    LabelAlign,
    StatusBar,
    Table,
    Tabs,
)

HEADER = "AVUI terminal probe — headless capability negotiation report"

APP_ID = "avui-terminal-probe"
ADDRESS_PREFIX = "avui://app/avui-terminal-probe/view/main/widget/"

SCREEN = Size(120, 30)
FRAME_TITLE = "terminal capability probe"
SUMMARY_TITLE = "=== summary ==="


def _yes(value: bool) -> str:
    """One report cell for a boolean capability."""

    return "yes" if value else "no"


def _joined(values) -> str:
    """One report cell for a discovery list (empty means none completed)."""

    text = ",".join(values)
    return text if text else "none"


def _pixel_text(pixel) -> str:
    """One report cell for the affirmed pixel geometry."""

    if pixel is None:
        return "none"
    return f"{pixel.width}x{pixel.height}"


def capability_pages(profile) -> tuple[tuple[str, tuple[tuple[str, str], ...]], ...]:
    """Project the negotiated profile onto the report's tab pages."""

    caps = profile
    return (
        (
            "input",
            (
                ("mouse mode", caps.input.mouse.value),
                (
                    "pixel mouse (1016)",
                    _yes(caps.input.mouse is MouseMode.PIXEL_1016),
                ),
                ("focus events", _yes(caps.input.focus_events)),
                ("bracketed paste", _yes(caps.input.bracketed_paste)),
                (
                    "keyboard protocol",
                    caps.input.keyboard_protocol.value,
                ),
                (
                    "kitty keyboard",
                    _yes(
                        caps.input.keyboard_protocol is KeyboardProtocol.KITTY
                    ),
                ),
            ),
        ),
        (
            "output",
            (
                ("cursor control", _yes(caps.output.cursor_control)),
                ("cursor shape", _yes(caps.output.cursor_shape)),
                ("window title", _yes(caps.output.title)),
                ("hyperlinks (OSC 8)", _yes(caps.output.hyperlinks)),
                ("clipboard (OSC 52)", caps.output.clipboard.value),
                (
                    "synchronized output",
                    _yes(caps.output.synchronized_output),
                ),
            ),
        ),
        (
            "color",
            (
                ("color depth", caps.color.level.value),
                (
                    "truecolor",
                    _yes(caps.color.level is ColorLevel.TRUECOLOR),
                ),
                ("NO_COLOR honored", _yes(caps.color.no_color)),
                ("default colors", _yes(caps.color.default_colors)),
            ),
        ),
        (
            "text",
            (
                ("bold", _yes(caps.attributes.bold)),
                ("dim", _yes(caps.attributes.dim)),
                ("italic", _yes(caps.attributes.italic)),
                ("underline", _yes(caps.attributes.underline)),
                ("reverse", _yes(caps.attributes.reverse)),
                ("blink", _yes(caps.attributes.blink)),
                ("strike", _yes(caps.attributes.strike)),
                ("utf-8", _yes(caps.unicode.utf8)),
                ("emoji wide", _yes(caps.unicode.emoji_wide)),
                (
                    "ambiguous width",
                    caps.unicode.ambiguous_width.value,
                ),
            ),
        ),
        (
            "geometry",
            (
                ("terminal size", f"{caps.size.width}x{caps.size.height}"),
                (
                    "in-band resize (DEC 2048)",
                    _yes(caps.size_capabilities.in_band_resize),
                ),
                (
                    "pixel geometry",
                    _pixel_text(caps.size_capabilities.pixel_size),
                ),
                ("discovery sources", _joined(caps.discovery.sources)),
                ("probes completed", _joined(caps.discovery.probes)),
                (
                    "probe timeout",
                    f"{caps.discovery.probe_timeout_ms} ms",
                ),
            ),
        ),
    )


def summary_lines(profile) -> list[str]:
    """The machine-readable block: one key=value line per real field."""

    caps = profile
    return [
        f"backend.name={caps.backend.name}",
        f"backend.version={caps.backend.version}",
        f"terminal.term={caps.terminal.term}",
        f"terminal.program={caps.terminal.program}",
        f"terminal.profile={caps.terminal.profile}",
        f"terminal.cache_key={caps.terminal.cache_key}",
        f"size={caps.size.width}x{caps.size.height}",
        "size_capabilities.in_band_resize="
        + _yes(caps.size_capabilities.in_band_resize),
        "size_capabilities.pixel_size="
        + _pixel_text(caps.size_capabilities.pixel_size),
        f"color.level={caps.color.level.value}",
        "truecolor=" + _yes(caps.color.level is ColorLevel.TRUECOLOR),
        "color.no_color=" + _yes(caps.color.no_color),
        "color.default_colors=" + _yes(caps.color.default_colors),
        "attributes.bold=" + _yes(caps.attributes.bold),
        "attributes.dim=" + _yes(caps.attributes.dim),
        "attributes.italic=" + _yes(caps.attributes.italic),
        "attributes.underline=" + _yes(caps.attributes.underline),
        "attributes.reverse=" + _yes(caps.attributes.reverse),
        "attributes.blink=" + _yes(caps.attributes.blink),
        "attributes.strike=" + _yes(caps.attributes.strike),
        "unicode.utf8=" + _yes(caps.unicode.utf8),
        "unicode.emoji_wide=" + _yes(caps.unicode.emoji_wide),
        f"unicode.ambiguous_width={caps.unicode.ambiguous_width.value}",
        f"input.mouse={caps.input.mouse.value}",
        "pixel_mouse="
        + _yes(caps.input.mouse is MouseMode.PIXEL_1016),
        "input.focus_events=" + _yes(caps.input.focus_events),
        "input.bracketed_paste=" + _yes(caps.input.bracketed_paste),
        f"input.keyboard_protocol={caps.input.keyboard_protocol.value}",
        "kitty_keyboard="
        + _yes(caps.input.keyboard_protocol is KeyboardProtocol.KITTY),
        "output.cursor_control=" + _yes(caps.output.cursor_control),
        "output.cursor_shape=" + _yes(caps.output.cursor_shape),
        "output.title=" + _yes(caps.output.title),
        "output.hyperlinks=" + _yes(caps.output.hyperlinks),
        f"output.clipboard={caps.output.clipboard.value}",
        "osc52=" + _yes(caps.output.clipboard is ClipboardMode.OSC52),
        "output.synchronized_output="
        + _yes(caps.output.synchronized_output),
        f"discovery.sources={_joined(caps.discovery.sources)}",
        f"discovery.probes={_joined(caps.discovery.probes)}",
        f"discovery.probe_timeout_ms={caps.discovery.probe_timeout_ms}",
    ]


def _page_table(page_name: str, rows) -> Table:
    """One tab page: a keyed two-column capability → value table."""

    model = TableModel(
        f"caps-{page_name}",
        "capability",
        (
            ColumnMeta("capability", "string", "fixed(28)"),
            ColumnMeta("value", "string", "fixed(30)"),
        ),
    )
    model.apply_merge(
        [{"capability": name, "value": value} for name, value in rows],
        MergePolicy.REPLACE,
    )
    return Table(WidgetConfig(f"caps-table-{page_name}"), model)


def compose_scene(profile) -> tuple[Dock, Tabs, StatusBar]:
    """Build the report document; return root, tab stack, and status bar."""

    pages = capability_pages(profile)
    page_names = tuple(name for name, _rows in pages)

    root = Dock(WidgetConfig("root"))
    title = Label(WidgetConfig("title"))
    title.set_text(HEADER)
    title.set_align(LabelAlign.CENTER)

    tabs = Tabs(WidgetConfig("report-tabs"))
    for page_name, rows in pages:
        tabs.add_child(_page_table(page_name, rows))

    frame = Frame(WidgetConfig("report-frame"))
    frame.set_title(FRAME_TITLE)
    frame.set_padding(1)
    frame.add_child(tabs)

    status = StatusBar(WidgetConfig("status"))
    status.set_fields(
        [
            {"id": "tab", "text": page_names[0], "width": "auto"},
            {
                "id": "pages",
                "text": f"{len(page_names)} capability pages · mounted view stack",
                "width": "flex",
            },
            {
                "id": "backend",
                "text": f"{profile.backend.name} {profile.backend.version}",
                "width": "auto",
                "align": "right",
            },
        ]
    )

    root.set_edges([DockEdge.TOP, DockEdge.FILL, DockEdge.BOTTOM])
    root.set_extents([Length.cells(1), Length.fill(), Length.cells(1)])
    root.add_child(title)
    root.add_child(frame)
    root.add_child(status)
    return root, tabs, status


def _render_pages(
    application: Application,
    backend,
    pipeline: FramePipeline,
    tabs: Tabs,
    status: StatusBar,
    page_names: tuple[str, ...],
) -> list[str]:
    """Walk the tab stack; return one framed section per page."""

    sections: list[str] = []
    for index, name in enumerate(page_names):
        tabs.set_active_index(index)
        status.set_field_text("tab", name)
        application.drain(4096)
        if index:
            # One frame per boundary: advance the virtual clock headlessly,
            # or let the real clock settle on a live terminal.
            if isinstance(application.clock, VirtualClock):
                application.clock.advance(1000)
                application.drain(4096)
            else:
                backend.wait_for_event(60)
        frame = pipeline.render_frame()
        if frame is None or not frame.commit_succeeded:
            raise RuntimeError(
                f"terminal probe frame did not commit for tab {name!r}"
            )
        sections.append(f"=== tab {name} ===\n{backend.plain_text()}")
    return sections


def _report(profile, sections: list[str]) -> str:
    """Assemble the full report: header, framed pages, summary block."""

    return (
        HEADER
        + "\n\n"
        + "\n\n".join(sections)
        + "\n\n"
        + SUMMARY_TITLE
        + "\n"
        + "\n".join(summary_lines(profile))
        + "\n"
    )


def run_headless() -> None:
    clock = VirtualClock()
    application = Application(APP_ID, clock)
    backend = HeadlessBackend(HeadlessConfig(SCREEN))
    backend.initialize()
    pipeline = FramePipeline(backend, application.clock)

    profile = backend.capabilities
    root, tabs, status = compose_scene(profile)
    page_names = tuple(name for name, _rows in capability_pages(profile))
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            address_prefix=ADDRESS_PREFIX,
        )
    )
    tree.mount_root(root)
    application.drain(4096)
    sections = _render_pages(
        application, backend, pipeline, tabs, status, page_names
    )
    sys.stdout.write(_report(profile, sections))
    backend.shutdown()


def run_live() -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("live=skipped reason=stdin-and-stdout-must-be-terminals")
        return
    from avui.backend import (
        AnsiVtBackend,
        AnsiVtConfig,
        make_posix_terminal_transport,
    )

    application = Application(APP_ID)
    backend = AnsiVtBackend(
        make_posix_terminal_transport(),
        AnsiVtConfig(),
        clock=application.clock,
        seq_source=application.next_sequence,
    )
    backend.initialize()
    pipeline = FramePipeline(backend, application.clock)

    profile = backend.capabilities
    root, tabs, status = compose_scene(profile)
    page_names = tuple(name for name, _rows in capability_pages(profile))
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            pipeline=pipeline,
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            address_prefix=ADDRESS_PREFIX,
        )
    )
    tree.mount_root(root)
    application.drain(4096)

    # The frames paint live on the terminal; only the summary is printed.
    _render_pages(application, backend, pipeline, tabs, status, page_names)
    print(SUMMARY_TITLE)
    for line in summary_lines(profile):
        print(line)
    print("live: probed the real terminal; clean exit")
    backend.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Render the backend capability negotiation report"
            " (or --live against the real terminal)."
        )
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="probe the real terminal through AnsiVtBackend (needs a TTY)",
    )
    arguments = parser.parse_args()
    if arguments.live:
        run_live()
        return
    run_headless()


if __name__ == "__main__":
    main()

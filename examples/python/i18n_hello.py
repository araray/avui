"""AVUI i18n hello — a localization greeting wall.

The localization showpiece of the example gallery: one 120x30 wall that
walks the public i18n surface (AVUI-I18N-001..004) one section at a
time. Four sections are captured, each behind a ``=== i18n: ... ===``
header:

* **greetings** — a Grid of one card per locale on the wall. Exactly one
  catalog ships as data (the builtin English catalog,
  ``resources/i18n/avui.catalog.en.v1.json``, loaded through
  ``avui.messages.english_catalog``), so the Portuguese and Japanese
  cards are powered by demo catalogs constructed in-memory through the
  public ``avui.catalog/v1`` grammar — the same constructor hosts use
  to ship their own translations. The ``pt-BR`` and ``ja`` chains place
  the English catalog last, so the en-only farewell message resolves
  through the ``CatalogChain`` fallback and each card shows it.
* **plural** — ``format_plural`` across locales: the shipped
  ``cli.items.selected`` family (one/other forms) beside the demo
  ``example.hello.unread`` families, including a Japanese other-only
  family (CLDR-style: every count is "other"). Category selection and
  the ``{count:number}`` rendering come from the injected service.
* **duration** — ``{elapsed:duration}`` rows: the shipped
  ``core.operation.duration`` message and the demo
  ``example.hello.sync`` message, with the ASCII-safe ``5m 30s`` /
  ``1h 2m 5.5s`` decomposition produced by ``AsciiLocalization``.
* **ascii fallback** — the raw UTF-8 greetings, their ``ascii_fold()``
  approximations (AVUI-I18N-004's public fold seam), and the C locale
  (``Locale.c()``, the ``LC_ALL=C`` model).

Run it:

    PYTHONPATH=python python examples/python/i18n_hello.py

The headless run is byte-deterministic (VirtualClock, frozen catalog
data), and its stdout is the golden fixture
``examples/fixtures/i18n-hello-frame.txt`` that the C++ twin
``./build/cpp/avui-example-i18n-hello`` compares itself against
byte-for-byte. Pass ``--live`` to walk the same wall on the real
terminal through ``AnsiVtBackend``; both stdin and stdout must be
terminals.
"""

from __future__ import annotations

import argparse
import sys

from avui.backend import HeadlessBackend, HeadlessConfig
from avui.core import Size, Visibility
from avui.i18n import (
    Argument,
    AsciiLocalization,
    Catalog,
    CatalogChain,
    Formatter,
    Locale,
    ascii_fold,
)
from avui.layout import (
    Axis,
    DockEdge,
    GridPlacement,
    LayoutEngine,
    LayoutEngineConfig,
    Length,
)
from avui.messages import english_catalog, translate, translate_plural
from avui.render import FramePipeline
from avui.runtime import Application, VirtualClock
from avui.style import StyleEngine, builtin_theme_names, load_builtin_theme
from avui.widget import Widget, WidgetConfig, WidgetTree, WidgetTreeConfig
from avui.widgets import (
    Dock,
    Frame,
    Grid,
    Label,
    LabelAlign,
    Stack,
    StatusBar,
    TextView,
)

HEADER = "AVUI i18n hello — one wall, three locales, one catalog grammar"

APP_ID = "avui-i18n-hello"
ADDRESS_PREFIX = "avui://app/avui-i18n-hello/view/main/widget/"

SCREEN = Size(120, 30)

# The demo catalogs are byte-identical literals in this file and in the C++
# twin; the C++ side builds them through Catalog::from_json_text over the
# same bytes, so both runtimes format the same message data. Only `en`
# carries the farewell message: the pt-BR and ja chains must resolve it
# through their English fallback.
EN_CATALOG_JSON = """{
  "schema": "avui.catalog/v1",
  "catalog_id": "avui.example.hello",
  "language": "en",
  "version": "1.0.0",
  "fallback": [],
  "messages": {
    "example.hello.greeting": {"text": "Hello, AVUI."},
    "example.hello.unread": {
      "plural": {
        "one": "You have {count:number} unread message.",
        "other": "You have {count:number} unread messages."
      }
    },
    "example.hello.sync": {"text": "Sync finished in {elapsed:duration}."},
    "example.hello.farewell": {"text": "Goodbye from AVUI."}
  }
}"""

PT_CATALOG_JSON = """{
  "schema": "avui.catalog/v1",
  "catalog_id": "avui.example.hello",
  "language": "pt-BR",
  "version": "1.0.0",
  "fallback": ["en"],
  "messages": {
    "example.hello.greeting": {"text": "Olá, AVUI."},
    "example.hello.unread": {
      "plural": {
        "one": "Você tem {count:number} mensagem não lida.",
        "other": "Você tem {count:number} mensagens não lidas."
      }
    },
    "example.hello.sync": {"text": "Sincronização concluída em {elapsed:duration}."}
  }
}"""

JA_CATALOG_JSON = """{
  "schema": "avui.catalog/v1",
  "catalog_id": "avui.example.hello",
  "language": "ja",
  "version": "1.0.0",
  "fallback": ["en"],
  "messages": {
    "example.hello.greeting": {"text": "こんにちは、AVUI。"},
    "example.hello.unread": {
      "plural": {
        "other": "未読メッセージが{count:number}件あります。"
      }
    },
    "example.hello.sync": {"text": "同期が{elapsed:duration}で完了しました。"}
  }
}"""

# One (stdout header, frame title) pair per wall section, in capture order.
SECTIONS: tuple[tuple[str, str], ...] = (
    ("greetings", "Greetings — one card per locale"),
    ("plural", "Plural — format_plural(count) per locale"),
    ("duration", "Duration — {elapsed:duration} per locale"),
    ("ascii fallback", "ASCII fallback — raw utf-8 and ascii_fold(text)"),
)

PLURAL_COUNTS: tuple[int, ...] = (1, 4)
DURATIONS: tuple[float, ...] = (330.0, 3725.5)


class Wall:
    """The composed wall document plus the per-section frame handles."""

    def __init__(self) -> None:
        self._service = AsciiLocalization()
        en_catalog = Catalog.from_json_text(EN_CATALOG_JSON)
        pt_catalog = Catalog.from_json_text(PT_CATALOG_JSON)
        ja_catalog = Catalog.from_json_text(JA_CATALOG_JSON)
        self.builtin = english_catalog()
        self._en = Formatter(
            CatalogChain([en_catalog]), self._service, Locale()
        )
        self._pt = Formatter(
            CatalogChain([pt_catalog, en_catalog]),
            self._service,
            Locale.parse("pt-BR"),
        )
        self._ja = Formatter(
            CatalogChain([ja_catalog, en_catalog]),
            self._service,
            Locale.parse("ja"),
        )
        self.root, self.section_frames = self._compose()

    def _compose(self):
        root = Dock(WidgetConfig("root"))
        title = Label(WidgetConfig("title"))
        title.set_text(HEADER)
        title.set_align(LabelAlign.CENTER)

        sections = Stack(WidgetConfig("sections"), Axis.VERTICAL)
        # One fill track per child position: whichever single section is
        # visible stretches to the full wall height.
        sections.set_tracks([Length.fill()] * len(SECTIONS))
        frames = [
            self._greetings_frame(),
            self._plural_frame(),
            self._duration_frame(),
            self._ascii_frame(),
        ]
        for index, frame in enumerate(frames):
            # One visible section at a time: the collapsed frames leave
            # layout entirely, so the visible one fills the wall.
            frame.set_visibility(
                Visibility.VISIBLE if index == 0 else Visibility.COLLAPSED
            )
            sections.add_child(frame)

        status = StatusBar(WidgetConfig("status"))
        status.set_fields(
            [
                {"id": "view", "text": "i18n hello", "width": "auto"},
                {
                    "id": "wall",
                    "text": "3 locales · avui.catalog/v1",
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
        root.add_child(sections)
        root.add_child(status)
        return root, frames

    def _framed(self, identifier: str, title: str, child: Widget) -> Frame:
        frame = Frame(WidgetConfig(identifier))
        frame.set_title(title)
        frame.set_padding(1)
        frame.add_child(child)
        return frame

    def _view(self, identifier: str) -> TextView:
        view = TextView(WidgetConfig(identifier))
        return view

    def _greetings_frame(self) -> Frame:
        """One card per locale; each shows its greeting plus its provenance."""

        def card(tag: str, provenance: str) -> Frame:
            greeting = {
                "en": self._en,
                "pt-BR": self._pt,
                "ja": self._ja,
            }[tag].format("example.hello.greeting").text
            view = self._view(f"card-view-{tag}")
            view.set_text(greeting + "\n" + provenance)
            frame = Frame(WidgetConfig(f"card-{tag}"))
            frame.set_title(tag)
            frame.set_padding(1)
            frame.add_child(view)
            return frame

        fallback_en = "fallback en: " + self._pt.format(
            "example.hello.farewell"
        ).text
        cards = Grid(WidgetConfig("cards"))
        cards.set_columns([Length.fr(1)] * 3)
        cards.set_placements([GridPlacement(0, column) for column in range(3)])
        cards.add_child(card("en", "catalog: avui.example.hello"))
        cards.add_child(card("pt-BR", fallback_en))
        cards.add_child(card("ja", fallback_en))
        return self._framed(
            "i18n-greetings", SECTIONS[0][1], cards
        )

    def _plural_frame(self) -> Frame:
        """format_plural rows: the shipped family beside the demo families."""

        view = self._view("plural-view")
        lines = ["shipped: cli.items.selected · demo: example.hello.unread"]
        for count in PLURAL_COUNTS:
            lines.append(
                f"en     {count} -> "
                + translate_plural("cli.items.selected", count, count=count)
            )
        for count in PLURAL_COUNTS:
            lines.append(
                f"pt-BR  {count} -> "
                + self._pt.format_plural(
                    "example.hello.unread",
                    count,
                    {"count": Argument.number(count)},
                ).text
            )
        lines.append(
            "ja     4 -> "
            + self._ja.format_plural(
                "example.hello.unread", 4, {"count": Argument.number(4)}
            ).text
        )
        view.set_text("\n".join(lines))
        return self._framed("i18n-plural", SECTIONS[1][1], view)

    def _duration_frame(self) -> Frame:
        """{elapsed:duration} rows across locales through the public service."""

        view = self._view("duration-view")
        lines = ["shipped: core.operation.duration · demo: example.hello.sync"]
        for seconds in DURATIONS:
            lines.append(
                f"en     {ascii_seconds(seconds)} -> "
                + translate("core.operation.duration", elapsed=seconds)
            )
        lines.append(
            "pt-BR  330s -> "
            + self._pt.format(
                "example.hello.sync", {"elapsed": Argument.duration(330.0)}
            ).text
        )
        lines.append(
            "ja     90s -> "
            + self._ja.format(
                "example.hello.sync", {"elapsed": Argument.duration(90.0)}
            ).text
        )
        view.set_text("\n".join(lines))
        return self._framed("i18n-duration", SECTIONS[2][1], view)

    def _ascii_frame(self) -> Frame:
        """Raw utf-8 greetings plus their ascii_fold() approximations."""

        view = self._view("ascii-view")
        c_locale = Locale.c()
        raw_pt = self._pt.format("example.hello.greeting").text
        raw_ja = self._ja.format("example.hello.greeting").text
        lines = [
            "raw pt-BR: " + raw_pt,
            "raw ja:    " + raw_ja,
            "fold pt:   " + ascii_fold(raw_pt),
            "fold ja:   " + ascii_fold(raw_ja),
            "locale c:  tag="
            + c_locale.to_tag()
            + " (ascii-degraded LC_ALL=C model)",
        ]
        view.set_text("\n".join(lines))
        return self._framed("i18n-ascii", SECTIONS[3][1], view)

    def summary_lines(self) -> tuple[str, ...]:
        """The trailing provenance lines, derived from the public catalog API."""

        return (
            f"builtin: {self.builtin.catalog_id} · {len(self.builtin)}"
            f" messages · {self.builtin.language}",
            "demo: avui.example.hello · locales en, pt-BR, ja"
            " · service AsciiLocalization",
        )


def ascii_seconds(seconds: float) -> str:
    """Chrome spelling of one duration input (matches the C++ twin)."""

    rendered = f"{seconds:.1f}".rstrip("0").rstrip(".")
    return rendered + "s"


def render_wall(application: Application, backend, pipeline: FramePipeline):
    """Walk the four sections; return (header, capture) blocks + summary."""
    clock = application.clock
    wall = Wall()
    tree = WidgetTree(
        WidgetTreeConfig(
            application.queue,
            pipeline=pipeline,
            style_engine=StyleEngine(
                load_builtin_theme(builtin_theme_names()[0]),
                backend.capabilities,
            ),
            layout_engine=LayoutEngine(LayoutEngineConfig(min_size=None)),
            address_prefix=ADDRESS_PREFIX,
        )
    )
    tree.mount_root(wall.root)
    application.drain(4096)

    blocks: list[tuple[str, str]] = []
    for index, (name, _title) in enumerate(SECTIONS):
        if index:
            wall.section_frames[index - 1].set_visibility(
                Visibility.COLLAPSED
            )
            wall.section_frames[index].set_visibility(Visibility.VISIBLE)
            application.drain(4096)
            if isinstance(clock, VirtualClock):
                clock.advance(1000)
            else:
                backend.wait_for_event(60)
            application.drain(4096)
        frame = pipeline.render_frame()
        if frame is None or not frame.commit_succeeded:
            raise RuntimeError(f"i18n hello frame did not commit at {name}")
        blocks.append(
            (f"=== i18n: {name} ===", backend.plain_text())
        )
    return blocks, wall.summary_lines()


def run_headless() -> None:
    clock = VirtualClock()
    application = Application(APP_ID, clock)
    backend = HeadlessBackend(HeadlessConfig(SCREEN))
    backend.initialize()
    pipeline = FramePipeline(backend, application.clock)
    blocks, summary = render_wall(application, backend, pipeline)
    backend.shutdown()
    body = "\n\n".join(header + "\n" + capture for header, capture in blocks)
    sys.stdout.write(
        HEADER + "\n\n" + body + "\n\n" + "\n".join(summary) + "\n"
    )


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
    blocks, _summary = render_wall(application, backend, pipeline)
    for header, capture in blocks:
        print(header)
        print(capture)
    print("live: walked the i18n greeting wall on the real terminal; clean exit")
    backend.shutdown()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render the localization greeting wall."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="render the wall on the real terminal (needs a TTY)",
    )
    arguments = parser.parse_args()
    if arguments.live:
        run_live()
        return
    run_headless()


if __name__ == "__main__":
    main()

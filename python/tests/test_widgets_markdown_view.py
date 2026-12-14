"""Native MarkdownView parsing, registry, projection, and navigation contracts."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest

from avui import ArgumentError
from avui.commands import CommandContext, CommandRegistry, CommandStatus
from avui.core import Rect, Size
from avui.events import EventRouter
from avui.focus import FocusManager, ScopeConfig
from avui.runtime import Event, EventEmitter, RuntimeQueue, VirtualClock
from avui.widget import (
    RegistrationResult,
    WidgetConfig,
    WidgetRegistry,
    WidgetTree,
    WidgetTreeConfig,
)
from avui.widget_schemas import builtin_widget_config_schemas
from avui.widgets import (
    MarkdownBlock,
    MarkdownBlockKind,
    MarkdownBlockRegistry,
    MarkdownLink,
    MarkdownView,
    TextBuffer,
    TextBufferConfig,
    register_markdown_block,
    register_markdown_highlight_adapter,
    register_markdown_renderer,
    register_markdown_widgets,
)
from avui.widgets.builtins import markdown_widget_registrations
from avui.widgets.markdown_view import (
    DEFAULT_MARKDOWN_BLOCKS,
    DEFAULT_MARKDOWN_BLOCK_BYTES,
    MARKDOWN_HEAD_TRUNCATED_MARKER,
    MARKDOWN_UNHIGHLIGHTED_SUFFIX,
    MAX_MARKDOWN_BLOCKS,
    MAX_MARKDOWN_HIGHLIGHT_THEME_BYTES,
    MAX_MARKDOWN_TOC_ENTRIES,
    _MARKDOWN_STYLE_PARTS,
    _MarkdownParser,
    _block_from_json,
    _block_to_json,
    _callable_origin,
    parse_markdown_append,
)

ROOT = Path(__file__).resolve().parents[2]
CORPUS_PATH = ROOT / "cpp" / "tests" / "widgets" / "data" / "markdown_block_corpus.jsonl"


class Clipboard:
    def __init__(self) -> None:
        self.value = ""
        self.write_ok = True
        self.raise_write = False
        self.writes = 0

    def write(self, text: str) -> bool:
        if self.raise_write:
            raise RuntimeError("clipboard fault")
        if not self.write_ok:
            return False
        self.value = text
        self.writes += 1
        return True

    def read(self) -> str | None:
        return self.value


@dataclass(slots=True)
class Harness:
    tree: WidgetTree
    queue: RuntimeQueue
    emitter: EventEmitter
    commands: CommandRegistry
    focus: FocusManager
    router: EventRouter
    clipboard: Clipboard
    widget_events: list[Event]
    diagnostics: list[str]

    def mount(self, view: MarkdownView, width: int = 8, height: int = 3) -> MarkdownView:
        self.tree.mount_root(view)
        view.measure(Size(width, height))
        view.arrange(Rect.from_xywh(0, 0, width, height))
        self.queue.drain()
        self.focus.push_scope(ScopeConfig("main", view))
        assert self.focus.focused is view
        return view

    def key(self, key: str) -> Event:
        return self.emitter.emit("input.key.pressed", {"key": key, "repeat": False})


def harness() -> Harness:
    clock = VirtualClock()
    sequence = 0

    def next_sequence() -> int:
        nonlocal sequence
        sequence += 1
        return sequence

    emitter = EventEmitter(next_sequence, clock, "markdown-view-test")
    commands = CommandRegistry(emitter)
    focus = FocusManager(emitter)
    router = EventRouter(emitter, commands)
    router.set_focus_manager(focus)
    queue = RuntimeQueue()
    clipboard = Clipboard()
    events: list[Event] = []
    diagnostics: list[str] = []
    tree = WidgetTree(
        WidgetTreeConfig(
            queue,
            command_registry=commands,
            focus_manager=focus,
            router=router,
            event_sink=events.append,
            diagnostic_sink=diagnostics.append,
            clipboard_service=clipboard,
        )
    )
    return Harness(
        tree,
        queue,
        emitter,
        commands,
        focus,
        router,
        clipboard,
        events,
        diagnostics,
    )


def corpus_records() -> list[dict[str, object]]:
    text = CORPUS_PATH.read_text(encoding="utf-8")
    records = [json.loads(line) for line in text.splitlines()]
    assert records, "shared markdown block corpus is empty"
    return records


def rejected(call: Callable[[], object]) -> ArgumentError:
    with pytest.raises(ArgumentError) as location:
        call()
    return location.value


def _render_alpha(block: MarkdownBlock) -> list[str]:
    return ["alpha"]


def _render_beta(block: MarkdownBlock) -> list[str]:
    return ["beta"]


def _render_cobol(block: MarkdownBlock) -> list[str]:
    return [f"(cobol) ```{block.language}"] + [
        f"(cobol) {line}" for line in block.lines
    ]


def _render_crash(block: MarkdownBlock) -> list[str]:
    raise RuntimeError("renderer fault")


ORIGIN_ALPHA = _callable_origin(_render_alpha)
ORIGIN_BETA = _callable_origin(_render_beta)
REGISTRY_SOURCE = "avui.widgets.markdown_view"


# -- parser corpus -------------------------------------------------------------


def test_block_corpus_chunked_feed_matches_expected_records() -> None:
    for record in corpus_records():
        comment = cast(str, record["comment"])
        chunks = cast(list[str], record["feed_chunks"])
        expected = cast(list[dict[str, object]], record["expected"])

        parser = _MarkdownParser()
        for chunk in chunks:
            parser.feed(chunk)
        chunked = [_block_to_json(block) for block in parser.finish()]
        assert chunked == expected, comment

        assert [
            _block_to_json(_block_from_json(entry)) for entry in expected
        ] == expected, comment

        whole = _MarkdownParser()
        whole.feed(cast(str, record["text"]))
        whole_blocks = [_block_to_json(block) for block in whole.finish()]
        streaming_blank_sensitive = comment in (
            # A chunk that ends in "\n" feeds a trailing blank line, so a
            # chunk boundary inside a construct legitimately regroups it.
            "continuation line merges into the last list item",
            "ordered markers, ten-cap, and a hostile long marker merge",
        )
        assert streaming_blank_sensitive or whole_blocks == expected, comment


def test_worker_entry_point_round_trips_parser_state() -> None:
    first = parse_markdown_append({"pending": None, "text": "# Head\n\n"})
    assert set(first) == {"state", "blocks"}
    first_blocks = cast(list[dict[str, object]], first["blocks"])
    assert [block["kind"] for block in first_blocks] == ["heading"]
    assert first_blocks[0]["slug"] == "head"

    second = parse_markdown_append(
        {"pending": first["state"], "text": "tail words\n"}
    )
    second_blocks = cast(list[dict[str, object]], second["blocks"])
    assert [block["kind"] for block in second_blocks] == ["paragraph"]
    assert [block["ordinal"] for block in second_blocks] == [1]
    assert cast(dict[str, object], second["state"])["tail"] == ""

    with pytest.raises(ValueError):
        parse_markdown_append(cast(dict[str, object], "nope"))
    with pytest.raises(ValueError):
        parse_markdown_append({"pending": None, "text": 1})
    with pytest.raises(ValueError):
        parse_markdown_append({"pending": "bad", "text": "x"})
    with pytest.raises(ValueError):
        parse_markdown_append({"pending": {"ordinal": 0}, "text": "x"})


# -- registry (WID-045) --------------------------------------------------------


def test_registry_reports_exact_duplicate_override_and_full_diagnostics() -> None:
    registry = MarkdownBlockRegistry()
    assert registry.register_renderer("dup", render=_render_alpha).ok is True
    duplicate = registry.register_renderer("dup", render=_render_beta)
    assert duplicate.ok is False
    assert duplicate.diagnostic == (
        f"markdown.renderer.duplicate: 'dup' is already registered "
        f"(existing origin {ORIGIN_ALPHA!r}, incoming origin {ORIGIN_BETA!r})"
    )
    override = registry.register_renderer(
        "dup", render=_render_beta, override_existing=True
    )
    assert override.ok is True
    assert override.diagnostic == (
        f"markdown.renderer.override: 'dup' registration replaced "
        f"(existing origin {ORIGIN_ALPHA!r}, incoming origin {ORIGIN_BETA!r})"
    )
    assert registry.renderer("dup") == (_render_beta, ORIGIN_BETA)

    invalid = registry.register_renderer("Bad!", render=_render_alpha)
    assert invalid.ok is False
    assert invalid.diagnostic == (
        "markdown.renderer.invalid-name: 'Bad!' must be lowercase "
        "letters, digits, or hyphens (64 bytes maximum)"
    )

    full = MarkdownBlockRegistry()
    for index in range(64):
        assert full.register_renderer(
            f"r{index:03d}", render=_render_alpha
        ).ok is True
    overflow = full.register_renderer("r-overflow", render=_render_alpha)
    assert overflow.ok is False
    assert overflow.diagnostic == (
        "markdown.renderer.full: renderer table is full (64 entries)"
    )

    kinds = MarkdownBlockRegistry()
    for name, render in (("alpha", _render_alpha), ("beta", _render_beta)):
        assert kinds.register_renderer(name, render=render).ok is True
    assert kinds.register_block(
        MarkdownBlockKind.HEADING, renderer="alpha"
    ).ok is True
    bound = kinds.register_block(MarkdownBlockKind.HEADING, renderer="beta")
    assert bound.ok is False
    assert bound.diagnostic == (
        f"markdown.block.duplicate: 'heading' is already bound "
        f"(existing origin {ORIGIN_ALPHA!r}, incoming origin {ORIGIN_BETA!r})"
    )
    rebound = kinds.register_block(
        MarkdownBlockKind.HEADING, renderer="beta", override_existing=True
    )
    assert rebound.ok is True
    assert rebound.diagnostic == (
        "markdown.block.override: 'heading' binding replaced "
        "(existing renderer 'alpha', incoming renderer 'beta')"
    )
    assert kinds.binding(MarkdownBlockKind.HEADING) == (
        "beta",
        DEFAULT_MARKDOWN_BLOCK_BYTES,
    )

    adapters = MarkdownBlockRegistry()
    for name, render in (("alpha", _render_alpha), ("beta", _render_beta)):
        assert adapters.register_renderer(name, render=render).ok is True
    assert adapters.register_highlight_adapter(
        "Python", renderer="alpha"
    ).ok is True
    duplicate_adapter = adapters.register_highlight_adapter(
        "PYTHON", renderer="beta"
    )
    assert duplicate_adapter.ok is False
    assert duplicate_adapter.diagnostic == (
        f"markdown.adapter.duplicate: 'python' is already registered "
        f"(existing origin {ORIGIN_ALPHA!r}, incoming origin {ORIGIN_BETA!r})"
    )
    override_adapter = adapters.register_highlight_adapter(
        "  PyThOn  ", renderer="beta", override_existing=True
    )
    assert override_adapter.ok is True
    assert override_adapter.diagnostic == (
        "markdown.adapter.override: 'python' adapter replaced "
        "(existing renderer 'alpha', incoming renderer 'beta')"
    )
    assert adapters.adapter("python") == ("beta", _render_beta, ORIGIN_BETA)
    assert adapters.max_bytes(MarkdownBlockKind.HEADING) == DEFAULT_MARKDOWN_BLOCK_BYTES

    saturated = MarkdownBlockRegistry()
    assert saturated.register_renderer("alpha", render=_render_alpha).ok is True
    for index in range(64):
        assert saturated.register_highlight_adapter(
            f"a{index:03d}", renderer="alpha"
        ).ok is True
    overflow_adapter = saturated.register_highlight_adapter(
        "a-overflow", renderer="alpha"
    )
    assert overflow_adapter.ok is False
    assert overflow_adapter.diagnostic == (
        "markdown.adapter.full: highlight adapter table is full (64 entries)"
    )


def test_registry_argument_failures_are_typed_and_contextual() -> None:
    registry = MarkdownBlockRegistry()
    assert registry.register_renderer("alpha", render=_render_alpha).ok is True

    def check(
        parameter: str, message: str, call: Callable[[], object]
    ) -> None:
        error = rejected(call)
        assert str(error) == message
        assert error.context == {"parameter": parameter, "source": REGISTRY_SOURCE}

    check(
        "name",
        "markdown renderer name must be a string",
        lambda: register_markdown_renderer(
            cast(str, 1), render=_render_alpha, registry=registry
        ),
    )
    check(
        "render",
        "markdown renderer must be callable",
        lambda: register_markdown_renderer(
            "x", render=cast(Callable[[MarkdownBlock], object], "nope"), registry=registry
        ),
    )
    check(
        "kind",
        "markdown block kind must be a MarkdownBlockKind",
        lambda: register_markdown_block(
            cast(MarkdownBlockKind, "heading"), renderer="alpha", registry=registry
        ),
    )
    check(
        "renderer",
        "markdown block renderer must be a registered name",
        lambda: register_markdown_block(
            MarkdownBlockKind.HEADING, renderer=cast(str, 1), registry=registry
        ),
    )
    check(
        "renderer",
        "markdown block renderer 'missing' is not registered",
        lambda: register_markdown_block(
            MarkdownBlockKind.HEADING, renderer="missing", registry=registry
        ),
    )
    def bad_cap_call(cap: object) -> Callable[[], object]:
        return lambda: register_markdown_block(
            MarkdownBlockKind.HEADING,
            renderer="alpha",
            max_bytes=cast(int, cap),
            registry=registry,
        )

    for bad_cap in (255, 2**20 + 1, True):
        check(
            "max_bytes",
            "markdown block byte cap is outside its supported range",
            bad_cap_call(bad_cap),
        )
    check(
        "language",
        "markdown highlight adapter language must be a string",
        lambda: register_markdown_highlight_adapter(
            cast(str, 1), renderer="alpha", registry=registry
        ),
    )
    def bad_language_call(language: object) -> Callable[[], object]:
        return lambda: register_markdown_highlight_adapter(
            cast(str, language), renderer="alpha", registry=registry
        )

    for bad_language in ("   ", "y" * 65):
        check(
            "language",
            "markdown highlight adapter language is outside its supported range",
            bad_language_call(bad_language),
        )
    check(
        "renderer",
        "markdown highlight adapter renderer must be a registered name",
        lambda: register_markdown_highlight_adapter(
            "py", renderer=cast(str, 1), registry=registry
        ),
    )
    check(
        "renderer",
        "markdown highlight adapter renderer 'missing' is not registered",
        lambda: register_markdown_highlight_adapter(
            "py", renderer="missing", registry=registry
        ),
    )
    check(
        "registry",
        "markdown registry must be a MarkdownBlockRegistry",
        lambda: register_markdown_renderer(
            "x",
            render=_render_alpha,
            registry=cast(MarkdownBlockRegistry, object()),
        ),
    )


# -- widget argument boundary -----------------------------------------------------


def test_markdown_view_argument_boundary_is_structured() -> None:
    constructor = rejected(
        lambda: MarkdownView(
            WidgetConfig("md"), TextBuffer(TextBufferConfig())
        )
    )
    assert str(constructor) == "markdown view manages its own buffer"
    assert constructor.context["parameter"] == "buffer"
    assert constructor.context["source"] == "avui.widgets.MarkdownView"

    view = MarkdownView(WidgetConfig("md"))

    def widget_error(
        operation: str, parameter: str, message: str, call: Callable[[], object]
    ) -> None:
        error = rejected(call)
        assert str(error) == message
        assert error.context["parameter"] == parameter
        assert error.context["source"] == (
            f"avui.widgets.markdown_view.MarkdownView.{operation}"
        )

    widget_error(
        "set_max_blocks",
        "value",
        "markdown view block bound must be an integer",
        lambda: view.set_max_blocks(True),
    )
    widget_error(
        "set_toc",
        "value",
        "markdown view toc flag must be a boolean",
        lambda: view.set_toc(1),  # type: ignore[arg-type]
    )
    widget_error(
        "set_anchors",
        "value",
        "markdown view anchor flag must be a boolean",
        lambda: view.set_anchors(0),  # type: ignore[arg-type]
    )
    widget_error(
        "set_highlight_theme",
        "value",
        "markdown view highlight theme must be a string",
        lambda: view.set_highlight_theme(1),  # type: ignore[arg-type]
    )
    widget_error(
        "append_markdown",
        "text",
        "markdown view append requires text",
        lambda: view.append_markdown(text=1),  # type: ignore[arg-type]
    )
    widget_error(
        "set_markdown",
        "text",
        "markdown view requires text",
        lambda: view.set_markdown(cast(str, 1)),
    )
    widget_error(
        "goto_anchor",
        "slug",
        "markdown view anchor must be a string",
        lambda: view.goto_anchor(cast(str, 1)),
    )
    widget_error(
        "activate_link",
        "ordinal",
        "markdown link ordinal must be an integer",
        lambda: view.activate_link(True),
    )

    assert view.set_max_blocks(1) is True
    assert view.max_blocks == 16
    assert view.set_max_blocks(10**9) is True
    assert view.max_blocks == MAX_MARKDOWN_BLOCKS
    view.set_highlight_theme("x" * 300)
    assert len(view.highlight_theme.encode("utf-8")) == MAX_MARKDOWN_HIGHLIGHT_THEME_BYTES

    assert rejected(lambda: MarkdownLink(-1, "label", "url", 0)).context[
        "parameter"
    ] == "ordinal"
    assert rejected(
        lambda: MarkdownLink(0, "label", cast(str, 1), 0)
    ).context["parameter"] == "url"
    assert rejected(
        lambda: MarkdownBlock(-1, MarkdownBlockKind.HEADING, ())
    ).context["parameter"] == "ordinal"
    assert rejected(
        lambda: MarkdownBlock(
            0, MarkdownBlockKind.HEADING, cast(tuple[str, ...], "x")
        )
    ).context["parameter"] == "lines"
    with pytest.raises(ValueError):
        MarkdownBlockKind("bogus")


# -- projection bounds ------------------------------------------------------------


def test_block_bound_evicts_the_head_and_marks_truncation() -> None:
    view = MarkdownView(WidgetConfig("evict"))
    view.set_max_blocks(16)
    for index in range(40):
        view.append_markdown(text=f"# h{index}\n\n")
    report = cast(dict[str, object], view.inspect()["markdown_view"])
    assert report["block_count"] == 16
    assert report["truncated_blocks"] == 24
    assert report["pending_bytes"] == 0
    export = view.export_text
    assert export.startswith("↑ 24 blocks truncated\n")
    assert len(export.splitlines()) == 17

    view.set_markdown("")
    report = cast(dict[str, object], view.inspect()["markdown_view"])
    assert report["block_count"] == 0
    assert report["truncated_blocks"] == 0
    assert view.export_text == ""


def test_oversized_blocks_head_truncate_with_visible_marker() -> None:
    view = MarkdownView(WidgetConfig("huge"))
    view.set_markdown("\n".join(["x" * 22000] * 4) + "\n")
    export = view.export_text
    assert export.count("x" * 22000) == 3
    assert export.endswith(MARKDOWN_HEAD_TRUNCATED_MARKER.replace("\\", "") + "\n")
    report = cast(dict[str, object], view.inspect()["markdown_view"])
    assert report["render_failures"] == 0
    assert report["truncated_blocks"] == 0

    record = next(
        item
        for item in corpus_records()
        if "clamps to the header" in cast(str, item["comment"])
    )
    wide = MarkdownView(WidgetConfig("wide"))
    wide.set_markdown(cast(str, record["text"]))
    assert MARKDOWN_HEAD_TRUNCATED_MARKER.replace("\\", "") in wide.export_text
    wide_report = cast(dict[str, object], wide.inspect()["markdown_view"])
    assert wide_report["render_failures"] == 0


def test_flood_append_stays_bounded_and_fast() -> None:
    view = MarkdownView(WidgetConfig("flood"))
    started = time.monotonic()
    for index in range(8192):
        view.append_markdown(text=f"# h{index}\n\n")
    elapsed = time.monotonic() - started
    assert elapsed < 30.0
    report = cast(dict[str, object], view.inspect()["markdown_view"])
    assert report["block_count"] == DEFAULT_MARKDOWN_BLOCKS
    assert report["truncated_blocks"] == 8192 - DEFAULT_MARKDOWN_BLOCKS
    assert report["pending_bytes"] == 0
    assert report["pending_text_bytes"] == 0
    assert len(view.export_text.splitlines()) == DEFAULT_MARKDOWN_BLOCKS + 1


# -- TOC, anchors, links ----------------------------------------------------------


def test_toc_and_anchor_navigation_use_deduplicated_slugs() -> None:
    runtime = harness()
    view = MarkdownView(WidgetConfig("toc"))
    runtime.mount(view, 8, 4)
    view.set_toc(True)
    view.set_markdown("## Section One\n\npara\n\n## Section Two\n\n## Section Two\n")
    assert [(entry.level, entry.title, entry.slug) for entry in view.toc_entries] == [
        (2, "Section One", "section-one"),
        (2, "Section Two", "section-two"),
        (2, "Section Two", "section-two-2"),
    ]
    assert view.goto_anchor("section-two-2") is True
    assert view.scroll_line == 3

    view.set_anchors(False)
    assert view.goto_anchor("section-one") is False
    assert "markdown-view.goto_anchor: anchors are disabled" in runtime.diagnostics
    view.set_anchors(True)
    assert view.goto_anchor("missing") is False
    assert (
        "markdown-view.goto_anchor: anchor 'missing' is not retained"
        in runtime.diagnostics
    )

    result = runtime.commands.invoke(
        "markdown.goto_anchor",
        {"slug": "section-one"},
        CommandContext(target=view),
    )
    assert result.status is CommandStatus.COMPLETED
    assert view.scroll_line == 0
    failed = runtime.commands.invoke(
        "markdown.goto_anchor",
        {"slug": ""},
        CommandContext(target=view),
    )
    assert failed.status is CommandStatus.FAILED


def test_toc_entries_clamp_at_the_bound() -> None:
    view = MarkdownView(WidgetConfig("clamped"))
    view.set_max_blocks(MAX_MARKDOWN_BLOCKS)
    view.set_toc(True)
    for index in range(300):
        view.append_markdown(text=f"# h{index}\n\n")
    assert len(view.toc_entries) == MAX_MARKDOWN_TOC_ENTRIES
    assert view.toc_truncated == 44
    view.set_toc(False)
    assert view.toc_entries == ()
    assert view.toc_truncated == 0


def test_enter_emits_link_intent_without_any_other_link_action() -> None:
    runtime = harness()
    view = MarkdownView(WidgetConfig("links"))
    runtime.mount(view, 8, 4)
    view.set_markdown(
        "[alpha](https://one.example/a)\n\n[beta](https://two.example/b)\n"
    )
    runtime.widget_events.clear()
    runtime.router.dispatch_input(runtime.key("Enter"))

    intents = [
        event
        for event in runtime.widget_events
        if event.type == "markdown.link_activated"
    ]
    assert len(intents) == 1
    assert intents[0].payload == {
        "ordinal": 0,
        "url": "https://one.example/a",
        "line_id": view.buffer.line(0).id,
    }
    assert [event.type for event in runtime.widget_events] == [
        "markdown.link_activated"
    ]

    assert view.activate_link(ordinal=1) is True
    assert view.activate_link(ordinal=99) is False
    selected = runtime.commands.invoke(
        "markdown.activate_link",
        {"ordinal": 1},
        CommandContext(target=view),
    )
    assert selected.status is CommandStatus.COMPLETED
    missing = runtime.commands.invoke(
        "markdown.activate_link",
        {"ordinal": 99},
        CommandContext(target=view),
    )
    assert missing.status is CommandStatus.FAILED

    runtime.widget_events.clear()
    view.set_markdown("plain text without links\n")
    runtime.router.dispatch_input(runtime.key("Enter"))
    assert not [
        event
        for event in runtime.widget_events
        if event.type == "markdown.link_activated"
    ]


def test_missing_adapter_degrades_to_plain_text_with_marker() -> None:
    view = MarkdownView(WidgetConfig("fence"))
    view.set_markdown("```python\nprint(1)\n```\n")
    assert MARKDOWN_UNHIGHLIGHTED_SUFFIX in view.export_text

    assert register_markdown_renderer("cobol-render", render=_render_cobol).ok is True
    assert (
        register_markdown_highlight_adapter("  CoBoL  ", renderer="cobol-render").ok
        is True
    )
    view.set_markdown("```cobol\nDISPLAY 1.\n```\n")
    export = view.export_text
    assert "(cobol) ```cobol" in export
    assert "(cobol) DISPLAY 1." in export
    assert MARKDOWN_UNHIGHLIGHTED_SUFFIX not in export


def test_renderer_crash_falls_back_to_unknown_and_counts_failure() -> None:
    assert register_markdown_renderer("crash-render", render=_render_crash).ok is True
    try:
        bound = register_markdown_block(
            MarkdownBlockKind.PARAGRAPH,
            renderer="crash-render",
            override_existing=True,
        )
        assert bound.ok is True
        view = MarkdownView(WidgetConfig("crash"))
        view.set_markdown("plain words\n")
        assert view.export_text.startswith("(unknown) plain words\n")
        report = cast(dict[str, object], view.inspect()["markdown_view"])
        assert report["render_failures"] == 1
    finally:
        restored = register_markdown_block(
            MarkdownBlockKind.PARAGRAPH,
            renderer="paragraph",
            override_existing=True,
        )
        assert restored.ok is True
    healed = MarkdownView(WidgetConfig("healed"))
    healed.set_markdown("plain words\n")
    assert healed.export_text == "plain words\n"
    assert cast(dict[str, object], healed.inspect()["markdown_view"])[
        "render_failures"
    ] == 0


def test_full_document_projection_matches_the_corpus_shape() -> None:
    record = corpus_records()[0]
    view = MarkdownView(WidgetConfig("document"))
    view.set_markdown(cast(str, record["text"]))
    assert view.export_text == (
        "# Title\n"
        "Intro with bold text.\n"
        "- one\n"
        "- two\n"
        "  - nested\n"
        "```python (unhighlighted)\n"
        "print(1)\n"
        "> quoted words\n"
        "| A | B |\n"
        "| --- | --- |\n"
        "| 1 | 2 |\n"
        "***\n"
        "Tail paragraph.\n"
    )
    decorations = view.line_decorations
    assert sorted(item.line_class for item in decorations.values()) == [
        "md-heading",
        "md-paragraph",
    ]
    spans = {
        item.line_class: [
            (span.grapheme_start, span.grapheme_end, span.style_part)
            for span in item.spans
        ]
        for item in decorations.values()
    }
    assert spans == {
        "md-heading": [(2, 7, "md-bold")],
        "md-paragraph": [(11, 15, "md-bold")],
    }
    buffer = view.buffer
    for line_id in decorations:
        assert buffer.find_line(line_id) is not None
    report = cast(dict[str, object], view.inspect()["markdown_view"])
    assert report["block_count"] == 8
    assert report["truncated_blocks"] == 0
    assert report["links"] == []


# -- shape, schema, linkage, registration -------------------------------------------


def test_widget_shape_schema_and_introspection_match_the_catalog() -> None:
    view = MarkdownView(WidgetConfig("shape"))
    assert view.properties.property_names == (
        "align",
        "anchors",
        "animated_loading",
        "follow",
        "highlight_theme",
        "line_numbers",
        "max_blocks",
        "parse_ansi",
        "selectable",
        "spinner",
        "toc",
        "wrap",
    )
    parts = view.style_parts
    assert parts[-12:] == _MARKDOWN_STYLE_PARTS
    assert len(set(parts)) == len(parts)

    report = cast(dict[str, object], view.inspect()["markdown_view"])
    assert set(report) == {
        "max_blocks",
        "toc",
        "anchors",
        "highlight_theme",
        "block_count",
        "truncated_blocks",
        "toc_entries",
        "toc_truncated",
        "links",
        "pending_bytes",
        "pending_text_bytes",
        "markup_diagnostics",
        "render_failures",
        "worker_active",
    }
    assert report["max_blocks"] == DEFAULT_MARKDOWN_BLOCKS
    assert report["toc"] is False
    assert report["anchors"] is True
    assert report["highlight_theme"] == ""
    assert report["block_count"] == 0
    assert report["truncated_blocks"] == 0
    assert report["toc_entries"] == []
    assert report["toc_truncated"] == 0
    assert report["links"] == []
    assert report["pending_bytes"] == 0
    assert report["pending_text_bytes"] == 0
    assert report["markup_diagnostics"] == ()
    assert report["render_failures"] == 0
    assert report["worker_active"] is False

    schema = builtin_widget_config_schemas()["markdown-view"]
    assert schema["$id"] == "avui.widget/markdown-view.config/v1"
    assert set(schema["properties"]) == {
        "type",
        "id",
        "tags",
        "classes",
        "constraints",
        "style",
        "theme",
        "source",
        "animated_loading",
        "wrap",
        "max_blocks",
        "toc",
        "anchors",
        "follow",
        "highlight_theme",
        "spinner",
    }
    assert schema["properties"]["max_blocks"] == {
        "type": "integer",
        "minimum": 16,
        "maximum": 4096,
        "default": 256,
        "x-avui-binding": "read-write",
    }
    assert schema["properties"]["anchors"] == {
        "type": "boolean",
        "default": True,
        "x-avui-binding": "read-write",
    }
    assert schema["properties"]["follow"] == {
        "type": "boolean",
        "default": True,
        "x-avui-binding": "read-write",
    }
    assert schema["properties"]["toc"] == {
        "type": "boolean",
        "default": False,
        "x-avui-binding": "read-write",
    }
    assert schema["properties"]["highlight_theme"] == {
        "type": "string",
        "default": "",
        "x-avui-binding": "read-write",
    }
    assert schema["properties"]["wrap"] == {
        "enum": ["none", "char", "word"],
        "default": "word",
        "x-avui-binding": "read-write",
    }
    assert schema["properties"]["source"] == {"type": "string", "minLength": 1}
    assert schema["required"] == ["type", "id"]


def test_module_keeps_highlighter_packages_at_arm_length() -> None:
    module = sys.modules["avui.widgets.markdown_view"]
    assert module is not None and module.__file__ is not None
    source = Path(module.__file__).read_text(encoding="utf-8")
    flat = " ".join(source.split())
    assert "pygments" not in flat
    assert "tree_sitter" not in flat
    assert "external highlighter packages" in flat

    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import avui.widgets.markdown_view; "
            "print('pygments' in sys.modules or 'tree_sitter' in sys.modules)",
        ],
        cwd=ROOT / "python",
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert probe.returncode == 0, probe.stderr
    assert probe.stdout.strip() == "False"


def test_registration_metadata_and_factory_match_python_catalog() -> None:
    registrations = markdown_widget_registrations()
    assert len(registrations) == 1
    entry = registrations[0]
    assert entry.name == "markdown-view"
    assert entry.type_name == "MarkdownView"
    assert entry.config_schema == "avui.widget/markdown-view.config/v1"
    assert entry.config_schema_document == builtin_widget_config_schemas()["markdown-view"]
    assert entry.state_version == 1
    assert entry.origin == "core"
    assert entry.focusable is True
    assert entry.child_container is False

    registry = WidgetRegistry()
    result = register_markdown_widgets(registry)
    assert isinstance(result, RegistrationResult)
    assert result.ok is True
    assert registry.lookup("markdown-view") is not None
    created = registry.create("markdown-view", WidgetConfig("created"))
    assert isinstance(created, MarkdownView)
    assert created.focusable is True
    assert created.max_blocks == DEFAULT_MARKDOWN_BLOCKS

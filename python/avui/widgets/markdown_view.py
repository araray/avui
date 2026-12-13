"""Bounded markdown projection over TextView (AVUI-WID-044/045).

The widget streams markdown text through a line-oriented block parser and
projects the parsed blocks into its own TextBuffer as styled plain lines.
Block rendering is delegated to a bounded name-addressed registry
(WID-045): eight block kinds plus an ``unknown`` fallback kind, eight
built-in renderers bound by default, and optional code-fence highlight
adapters that are referenced by language name only. No external
highlighter packages are bundled; a fenced block with a declared
language and no registered adapter renders as plain text with an
``(unhighlighted)`` marker on the fence info line.

Design notes that both runtimes rely on:

* Streaming feeds may split a line across chunks, so the parser keeps a
  partial-line tail. Input is split on ``\\n`` before per-line
  sanitization, because sanitization itself removes newlines.
* Links are inert: activation emits a ``markdown.link_activated``
  intent event and nothing else. OSC 8 hyperlinks are not adopted
  because TextBuffer strips OSC sequences and no backend surface for
  them exists.
* Off-thread parsing is available through the widget-worker facility
  when the runtime provides one; the worker round-trips exact-JSON
  parser state. The C++ twin parses inline on the writer thread until a
  C++ worker facility exists.
* Overflow evicts the oldest blocks: the first eviction rebuilds the
  projection behind a head marker line, and every later eviction erases
  the evicted lines and rewrites the marker in place, so retained line
  identities stay stable. Buffer-level eviction remains a backstop that
  consumers tolerate by revalidating line identities.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any
import weakref

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandResult,
    HandlerTier,
)
from avui.errors import ArgumentError
from avui.events import EventContext
from avui.render import Attr, Style
from avui.style.markup import parse_markup
from avui.style.tokens import TokenTable
from avui.text import grapheme_clusters, graphemes, sanitize
from avui.widget import (
    InvalidationClass,
    Property,
    PropertyDeclaration,
    WidgetConfig,
)
from avui.runtime.widget_worker import WidgetWorkerCompletion, WidgetWorkerFacility

from .text_buffer import (
    DEFAULT_TEXT_LINE_BYTES,
    TextBuffer,
    TextBufferConfig,
    TextBufferPoint,
)
from .text_view import (
    MAX_TEXT_DECORATION_SPANS_PER_LINE,
    MAX_TEXT_LINE_DECORATIONS,
    TextDecorationSpan,
    TextLineDecoration,
    TextView,
)

DEFAULT_MARKDOWN_BLOCKS = 256
MIN_MARKDOWN_BLOCKS = 16
MAX_MARKDOWN_BLOCKS = 4096
DEFAULT_MARKDOWN_BLOCK_BYTES = 65536
MIN_MARKDOWN_BLOCK_BYTES = 256
MAX_MARKDOWN_BLOCK_BYTES = 1048576
MAX_MARKDOWN_TOC_ENTRIES = 256
MAX_MARKDOWN_LINKS = 1024
MAX_MARKDOWN_BLOCK_LINES = 1024
MAX_MARKDOWN_PENDING_BYTES = 1048576
MAX_MARKDOWN_SLUG_BYTES = 96
MAX_MARKDOWN_HEADING_LEVEL = 6
MAX_MARKDOWN_LIST_DEPTH = 8
MAX_MARKDOWN_QUOTE_DEPTH = 8
MAX_MARKDOWN_RENDERERS = 64
MAX_MARKDOWN_HIGHLIGHT_ADAPTERS = 64
MAX_MARKDOWN_LANGUAGE_BYTES = 64
MAX_MARKDOWN_OCCUPIED_SLUGS = 4096
MAX_MARKDOWN_INLINE_DEPTH = 8
MAX_MARKDOWN_HIGHLIGHT_THEME_BYTES = 64
MAX_MARKDOWN_DIAGNOSTICS = 64
_MAX_TEXT_BUFFER_LINES = 1100001

MARKDOWN_HEAD_TRUNCATED_MARKER = "… \\[block truncated]"
MARKDOWN_UNKNOWN_PREFIX = "(unknown) "
MARKDOWN_UNHIGHLIGHTED_SUFFIX = " (unhighlighted)"

_ASCII_PUNCTUATION = "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"
_ASCII_WHITESPACE = " \t\r\f\v"
_REGISTRY_SOURCE = "avui.widgets.markdown_view"

_SPAN_ATTR_PARTS: tuple[tuple[Attr, str], ...] = (
    (Attr.BOLD, "md-bold"),
    (Attr.ITALIC, "md-italic"),
    (Attr.REVERSE, "md-code"),
    (Attr.UNDERLINE, "md-link"),
)

_MARKDOWN_STYLE_PARTS: tuple[str, ...] = (
    "line-md-heading",
    "line-md-paragraph",
    "line-md-list",
    "line-md-code_fence",
    "line-md-block_quote",
    "line-md-table",
    "line-md-thematic_break",
    "line-md-unknown",
    "span-md-bold",
    "span-md-italic",
    "span-md-code",
    "span-md-link",
)


class MarkdownBlockKind(str, Enum):
    """Closed domain of markdown block kinds, including the fallback."""

    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST = "list"
    CODE_FENCE = "code_fence"
    BLOCK_QUOTE = "block_quote"
    TABLE = "table"
    THEMATIC_BREAK = "thematic_break"
    UNKNOWN = "unknown"

    def renderer_name(self) -> str:
        return self.value.replace("_", "-")


def _markdown_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=source,
        context=context,
    )


def _bounded_grapheme_bytes(value: str, maximum: int) -> str:
    used = 0
    output: list[str] = []
    for cluster in graphemes(value):
        width = len(cluster.encode("utf-8"))
        if used + width > maximum:
            break
        output.append(cluster)
        used += width
    return "".join(output)


@dataclass(frozen=True, slots=True)
class MarkdownBlock:
    """One parsed block with its significant lines and typed structure."""

    ordinal: int
    kind: MarkdownBlockKind
    lines: tuple[str, ...]
    heading_level: int = 0
    list_items: tuple[tuple[int, str, str], ...] = ()
    language: str = ""
    table_rows: tuple[tuple[str, ...], ...] = ()
    truncated: bool = False
    slug: str = ""
    byte_length: int = 0
    quote_depth: int = 0

    def __post_init__(self) -> None:
        source = "avui.widgets.MarkdownBlock"
        if type(self.ordinal) is not int or isinstance(self.ordinal, bool) or self.ordinal < 0:
            raise _markdown_argument(
                "markdown block ordinal must be a non-negative integer",
                "ordinal",
                source,
            )
        if not isinstance(self.kind, MarkdownBlockKind):
            raise _markdown_argument(
                "markdown block kind must be a MarkdownBlockKind",
                "kind",
                source,
            )
        if not isinstance(self.lines, tuple) or any(
            not isinstance(line, str) for line in self.lines
        ):
            raise _markdown_argument(
                "markdown block lines must be a tuple of strings",
                "lines",
                source,
            )
        for field_name in ("heading_level", "quote_depth"):
            value = getattr(self, field_name)
            if type(value) is not int or isinstance(value, bool) or value < 0:
                raise _markdown_argument(
                    "markdown block level fields must be non-negative integers",
                    field_name,
                    source,
                )
        if not isinstance(self.list_items, tuple) or any(
            not isinstance(item, tuple)
            or len(item) != 3
            or type(item[0]) is not int
            or not isinstance(item[1], str)
            or not isinstance(item[2], str)
            for item in self.list_items
        ):
            raise _markdown_argument(
                "markdown block list items must be (depth, marker, text) tuples",
                "list_items",
                source,
            )
        if not isinstance(self.language, str):
            raise _markdown_argument(
                "markdown block language must be a string",
                "language",
                source,
            )
        if not isinstance(self.table_rows, tuple) or any(
            not isinstance(row, tuple) or any(not isinstance(cell, str) for cell in row)
            for row in self.table_rows
        ):
            raise _markdown_argument(
                "markdown block table rows must be tuples of strings",
                "table_rows",
                source,
            )
        if type(self.truncated) is not bool:
            raise _markdown_argument(
                "markdown block truncation flag must be a boolean",
                "truncated",
                source,
            )
        if not isinstance(self.slug, str):
            raise _markdown_argument(
                "markdown block slug must be a string",
                "slug",
                source,
            )
        if type(self.byte_length) is not int or isinstance(self.byte_length, bool) or self.byte_length < 0:
            raise _markdown_argument(
                "markdown block byte length must be a non-negative integer",
                "byte_length",
                source,
            )


@dataclass(frozen=True, slots=True)
class MarkdownTocEntry:
    """One retained table-of-contents heading projection."""

    ordinal: int
    level: int
    title: str
    slug: str

    def __post_init__(self) -> None:
        source = "avui.widgets.MarkdownTocEntry"
        if type(self.ordinal) is not int or isinstance(self.ordinal, bool) or self.ordinal < 0:
            raise _markdown_argument(
                "markdown toc ordinal must be a non-negative integer",
                "ordinal",
                source,
            )
        if type(self.level) is not int or isinstance(self.level, bool) or not 1 <= self.level <= MAX_MARKDOWN_HEADING_LEVEL:
            raise _markdown_argument(
                "markdown toc level must be a heading level",
                "level",
                source,
            )
        for field_name in ("title", "slug"):
            if not isinstance(getattr(self, field_name), str):
                raise _markdown_argument(
                    "markdown toc fields must be strings",
                    field_name,
                    source,
                )


@dataclass(frozen=True, slots=True)
class MarkdownLink:
    """One inert link record with its stable ordinal and host line."""

    ordinal: int
    label: str
    url: str
    line_id: int

    def __post_init__(self) -> None:
        source = "avui.widgets.MarkdownLink"
        if type(self.ordinal) is not int or isinstance(self.ordinal, bool) or self.ordinal < 0:
            raise _markdown_argument(
                "markdown link ordinal must be a non-negative integer",
                "ordinal",
                source,
            )
        for field_name in ("label", "url"):
            if not isinstance(getattr(self, field_name), str):
                raise _markdown_argument(
                    "markdown link fields must be strings",
                    field_name,
                    source,
                )
        if type(self.line_id) is not int or isinstance(self.line_id, bool) or self.line_id < 0:
            raise _markdown_argument(
                "markdown link line identity must be a non-negative integer",
                "line_id",
                source,
            )


@dataclass(frozen=True, slots=True)
class MarkdownRegistryResult:
    """Outcome of one markdown registry registration attempt."""

    ok: bool
    diagnostic: str = ""

    def __post_init__(self) -> None:
        if type(self.ok) is not bool:
            raise _markdown_argument(
                "markdown registry result status must be a boolean",
                "ok",
                _REGISTRY_SOURCE,
            )
        if not isinstance(self.diagnostic, str):
            raise _markdown_argument(
                "markdown registry result diagnostic must be a string",
                "diagnostic",
                _REGISTRY_SOURCE,
            )


@dataclass(frozen=True, slots=True)
class _RenderedLine:
    markup: str
    links: tuple[tuple[str, str], ...] = ()


@dataclass(slots=True)
class _FenceState:
    char: str
    length: int
    language: str
    lines: list[str]
    open_text: str


@dataclass(slots=True)
class _TableState:
    header: tuple[str, ...]
    delimiter: tuple[str, ...]
    rows: list[tuple[str, ...]]
    truncated: bool
    raw: list[str]


@dataclass(slots=True)
class _QuoteState:
    depth: int
    lines: list[str]


@dataclass(slots=True)
class _ListState:
    items: list[tuple[int, str, str]]
    raw: list[str]


@dataclass(frozen=True, slots=True)
class _ProjectedLine:
    text: str
    spans: tuple[TextDecorationSpan, ...]
    link_drafts: tuple[tuple[int, str, str], ...]


@dataclass(slots=True)
class _ProjectedBlock:
    block: MarkdownBlock
    lines: tuple[_ProjectedLine, ...]
    line_ids: list[int]


_TOKEN_TABLE = TokenTable()
_TOKEN_TABLE.define("md.bold", Style(attrs=Attr.BOLD))
_TOKEN_TABLE.define("md.italic", Style(attrs=Attr.ITALIC))
_TOKEN_TABLE.define("md.code", Style(attrs=Attr.REVERSE))
_TOKEN_TABLE.define("md.link", Style(attrs=Attr.UNDERLINE))


def _escape_markup(text: str) -> str:
    return text.replace("\\", "\\\\").replace("[", "\\[")


def _is_ascii_digit(character: str) -> bool:
    return "0" <= character <= "9"


def _is_ascii_alnum(character: str) -> bool:
    return (
        "a" <= character <= "z"
        or "A" <= character <= "Z"
        or "0" <= character <= "9"
    )


def _ascii_whitespace_tokens(value: str) -> list[str]:
    tokens: list[str] = []
    current: list[str] = []
    for character in value:
        if character in _ASCII_WHITESPACE:
            if current:
                tokens.append("".join(current))
                current = []
            continue
        current.append(character)
    if current:
        tokens.append("".join(current))
    return tokens


def _payload_value(context: EventContext, key: str) -> Any:
    event = getattr(context, "event", None)
    payload = getattr(event, "payload", None)
    if isinstance(payload, Mapping):
        return payload.get(key)
    return None


def _payload_string(context: EventContext, key: str) -> str:
    value = _payload_value(context, key)
    return value if isinstance(value, str) else ""


def _find_closing_bracket(text: str, open_index: int) -> int:
    index = open_index + 1
    while index < len(text):
        if text[index] == "]":
            return index
        index += 1
    return -1


def _find_backtick_run(text: str, start: int, run: int) -> int:
    index = start
    while index < len(text):
        if text[index] == "`":
            length = 0
            while index + length < len(text) and text[index + length] == "`":
                length += 1
            if length == run:
                return index
            index += length
            continue
        index += 1
    return -1


def _autolink_target(inner: str) -> str | None:
    if not inner:
        return None
    if not ("a" <= inner[0] <= "z" or "A" <= inner[0] <= "Z"):
        return None
    index = 1
    colon = -1
    while index < len(inner):
        character = inner[index]
        if character == ":":
            colon = index
            break
        if not (_is_ascii_alnum(character) or character in "+.-"):
            return None
        index += 1
    if colon < 2 or colon > 32 or colon + 1 >= len(inner):
        return None
    for character in inner:
        if character in _ASCII_WHITESPACE:
            return None
    return inner


def _inline_to_markup(
    text: str, depth: int = 0
) -> tuple[str, tuple[tuple[str, str], ...]]:
    """Convert one run of inline markdown to AVUI markup.

    Pure index loops, no regular expressions, so the C++ twin mirrors
    this function byte-exactly. Records one (label, url) pair per link.
    """

    if depth >= MAX_MARKDOWN_INLINE_DEPTH:
        return _escape_markup(text), ()
    parts: list[str] = []
    links: list[tuple[str, str]] = []
    length = len(text)
    index = 0
    literal_start = 0

    def flush(upto: int) -> None:
        nonlocal literal_start
        if upto > literal_start:
            parts.append(_escape_markup(text[literal_start:upto]))
        literal_start = index

    while index < length:
        character = text[index]
        if character == "\\":
            if index + 1 < length and text[index + 1] in _ASCII_PUNCTUATION:
                flush(index)
                parts.append(_escape_markup(text[index + 1]))
                index += 2
                literal_start = index
                continue
            index += 1
            continue
        if character == "`":
            run = 1
            while index + run < length and text[index + run] == "`":
                run += 1
            close = _find_backtick_run(text, index + run, run)
            if close >= 0:
                flush(index)
                parts.append("[md.code]" + _escape_markup(text[index + run:close]) + "[/]")
                index = close + run
                literal_start = index
                continue
            index += run
            continue
        if character == "!" and index + 1 < length and text[index + 1] == "[":
            closed = _find_closing_bracket(text, index + 1)
            if closed >= 0 and closed + 1 < length and text[closed + 1] == "(":
                url_end = text.find(")", closed + 2)
                if url_end >= 0:
                    flush(index)
                    parts.append(_escape_markup(text[index + 2:closed]))
                    index = url_end + 1
                    literal_start = index
                    continue
            index += 1
            continue
        if character == "[":
            closed = _find_closing_bracket(text, index)
            if closed >= 0 and closed + 1 < length and text[closed + 1] == "(":
                url_end = text.find(")", closed + 2)
                if url_end >= 0:
                    flush(index)
                    label = text[index + 1:closed]
                    url = text[closed + 2:url_end]
                    parts.append("[md.link]" + _escape_markup(label) + "[/]")
                    links.append((label, url))
                    index = url_end + 1
                    literal_start = index
                    continue
            flush(index)
            parts.append("\\[")
            index += 1
            literal_start = index
            continue
        if character == "*" and index + 1 < length and text[index + 1] == "*":
            close = text.find("**", index + 2)
            if close >= 0:
                flush(index)
                inner, inner_links = _inline_to_markup(text[index + 2:close], depth + 1)
                parts.append("[md.bold]" + inner + "[/]")
                links.extend(inner_links)
                index = close + 2
                literal_start = index
                continue
            flush(index)
            parts.append(_escape_markup("**"))
            index += 2
            literal_start = index
            continue
        if character == "*" or (
            character == "_" and (index == 0 or not _is_ascii_alnum(text[index - 1]))
        ):
            close = text.find(character, index + 1)
            if close > index + 1:
                flush(index)
                inner, inner_links = _inline_to_markup(text[index + 1:close], depth + 1)
                parts.append("[md.italic]" + inner + "[/]")
                links.extend(inner_links)
                index = close + 1
                literal_start = index
                continue
            flush(index)
            parts.append(_escape_markup(character))
            index += 1
            literal_start = index
            continue
        if character == "<":
            close = text.find(">", index + 1)
            if close >= 0:
                target = _autolink_target(text[index + 1:close])
                if target is not None:
                    flush(index)
                    parts.append("[md.link]" + _escape_markup(target) + "[/]")
                    links.append((target, target))
                    index = close + 1
                    literal_start = index
                    continue
            index += 1
            continue
        index += 1
    flush(length)
    return "".join(parts), tuple(links)


def _heading_slug(text: str, occupied: dict[str, int]) -> str:
    lowered = text.lower()
    pieces: list[str] = []
    for character in lowered:
        if "a" <= character <= "z" or "0" <= character <= "9" or character == "-":
            pieces.append(character)
            continue
        if pieces and pieces[-1] != "-":
            pieces.append("-")
    slug = "".join(pieces).strip("-")[:MAX_MARKDOWN_SLUG_BYTES]
    if not slug:
        slug = "section"
    base = slug
    count = occupied.get(base, 0) + 1
    if base in occupied or len(occupied) < MAX_MARKDOWN_OCCUPIED_SLUGS:
        occupied[base] = count
        if count > 1:
            slug = f"{base}-{count}"[:MAX_MARKDOWN_SLUG_BYTES]
    return slug


def _parse_heading(line: str) -> tuple[int, str] | None:
    if not line or line[0] != "#":
        return None
    level = 0
    while level < len(line) and line[level] == "#":
        level += 1
    if level > MAX_MARKDOWN_HEADING_LEVEL:
        return None
    if level == len(line):
        return level, ""
    if line[level] != " ":
        return None
    return level, line[level:].strip()


def _is_thematic_break(line: str) -> bool:
    stripped = line.strip()
    if len(stripped) < 3:
        return False
    markers = 0
    for character in stripped:
        if character == " ":
            continue
        if character in "-*_":
            markers += 1
            continue
        return False
    return markers >= 3


def _parse_fence_open(line: str) -> tuple[str, int, str] | None:
    if not line or line[0] not in "`~":
        return None
    char = line[0]
    run = 0
    while run < len(line) and line[run] == char:
        run += 1
    if run < 3:
        return None
    language = ""
    for token in _ascii_whitespace_tokens(line[run:].strip()):
        language = token
        break
    return char, run, _bounded_grapheme_bytes(language, MAX_MARKDOWN_LANGUAGE_BYTES)


def _is_fence_close(line: str, fence: _FenceState) -> bool:
    if not line or line[0] != fence.char:
        return False
    run = 0
    while run < len(line) and line[run] == fence.char:
        run += 1
    return run >= fence.length and not line[run:].strip()


def _parse_list_item(line: str) -> tuple[int, str, str] | None:
    indent = 0
    length = len(line)
    while indent < length and line[indent] == " ":
        indent += 1
    rest = line[indent:]
    if not rest:
        return None
    marker_end = -1
    if rest[0] in "-*+":
        if len(rest) < 2 or rest[1] != " ":
            return None
        marker_end = 1
    else:
        index = 0
        while index < len(rest) and index < 9 and _is_ascii_digit(rest[index]):
            index += 1
        if index == 0 or index >= len(rest) or rest[index] not in ".)":
            return None
        marker_end = index
    if marker_end + 1 >= len(rest) or rest[marker_end + 1] != " ":
        return None
    if rest[0] in "-*+":
        marker = rest[0]
    else:
        marker = rest[: marker_end + 1]
    depth = 1 + indent // 2
    if depth > MAX_MARKDOWN_LIST_DEPTH:
        depth = MAX_MARKDOWN_LIST_DEPTH
    return depth, marker, rest[marker_end + 2:].strip()


def _split_cells(line: str) -> list[str]:
    inner = line
    if inner.startswith("|"):
        inner = inner[1:]
    if inner.endswith("|"):
        inner = inner[:-1]
    return [cell.strip() for cell in inner.split("|")]


def _is_delimiter_cell(cell: str) -> bool:
    if not cell:
        return False
    index = 0
    if cell[index] == ":":
        index += 1
    dashes = 0
    while index < len(cell) and cell[index] == "-":
        dashes += 1
        index += 1
    if index < len(cell) and cell[index] == ":":
        index += 1
    return dashes >= 1 and index == len(cell)


def _is_table_delimiter(line: str) -> bool:
    if "|" not in line:
        return False
    cells = _split_cells(line)
    if not cells:
        return False
    return all(_is_delimiter_cell(cell) for cell in cells)


def _parse_table_row(line: str, width: int) -> tuple[str, ...]:
    cells = _split_cells(line)
    if len(cells) > width:
        cells = cells[:width]
    while len(cells) < width:
        cells.append("")
    return tuple(cells)


def _parse_table_header(line: str) -> tuple[str, ...]:
    return tuple(_split_cells(line))


_PARSER_STATE_FIELDS = frozenset(
    {
        "ordinal",
        "occupied",
        "paragraph",
        "fence",
        "table",
        "quote",
        "list",
        "pending_bytes",
        "overflow",
        "tail",
    }
)

_BLOCK_FIELDS = frozenset(
    {
        "ordinal",
        "kind",
        "lines",
        "heading_level",
        "list_items",
        "language",
        "table_rows",
        "truncated",
        "slug",
        "byte_length",
        "quote_depth",
    }
)


def _state_int(payload: Mapping[str, object], key: str) -> int:
    value = payload.get(key)
    if type(value) is not int or isinstance(value, bool) or not 0 <= value < 2**63:
        raise ValueError(f"markdown parser state field {key!r} must be a bounded integer")
    return value


def _state_str(payload: Mapping[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        raise ValueError(f"markdown parser state field {key!r} must be a string")
    return value


def _state_bool(payload: Mapping[str, object], key: str) -> bool:
    value = payload.get(key)
    if type(value) is not bool:
        raise ValueError(f"markdown parser state field {key!r} must be a boolean")
    return value


def _state_str_list(payload: Mapping[str, object], key: str) -> list[str]:
    value = payload.get(key)
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"markdown parser state field {key!r} must be a string list")
    return value


def _state_mapping(payload: Mapping[str, object], key: str) -> Mapping[str, object] | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError(f"markdown parser state field {key!r} must be an object or null")
    return value


class _MarkdownParser:
    """Streaming block parser: feed text, finish, drain emitted blocks.

    At most one construct is open at a time. ``feed`` may split a line
    across calls; the partial tail is retained and prepended to the next
    feed. ``drain`` hands emitted blocks to the caller and forgets
    them, so both the inline and the worker path stay bounded.
    """

    def __init__(self) -> None:
        self._ordinal = 0
        self._occupied: dict[str, int] = {}
        self._paragraph: list[str] = []
        self._fence: _FenceState | None = None
        self._table: _TableState | None = None
        self._quote: _QuoteState | None = None
        self._list: _ListState | None = None
        self._pending_bytes = 0
        self._overflow = False
        self._tail = ""
        self._emitted: list[MarkdownBlock] = []

    def feed(self, text: str) -> None:
        if not isinstance(text, str):
            raise ValueError("markdown parser feed requires text")
        if not text:
            return
        if self._tail:
            text = self._tail + text
            self._tail = ""
        pieces = text.split("\n")
        if not text.endswith("\n"):
            self._tail = pieces[-1]
            pieces = pieces[:-1]
        for piece in pieces:
            self._feed_line(sanitize(piece))

    def finish(self) -> tuple[MarkdownBlock, ...]:
        if self._tail:
            line = sanitize(self._tail)
            self._tail = ""
            self._feed_line(line)
        if self._fence is not None:
            self._emit_unterminated_fence()
        if self._table is not None:
            self._emit_unterminated_table()
        if self._quote is not None:
            self._emit_quote()
        if self._list is not None:
            self._emit_list()
        if self._paragraph:
            self._emit_paragraph()
        return self.drain()

    def drain(self) -> tuple[MarkdownBlock, ...]:
        blocks = tuple(self._emitted)
        self._emitted.clear()
        return blocks

    @property
    def pending_bytes(self) -> int:
        return self._pending_bytes

    def to_state(self) -> dict[str, object]:
        return {
            "ordinal": self._ordinal,
            "occupied": [
                [slug, count] for slug, count in sorted(self._occupied.items())
            ],
            "paragraph": list(self._paragraph) if self._paragraph else None,
            "fence": (
                None
                if self._fence is None
                else {
                    "char": self._fence.char,
                    "length": self._fence.length,
                    "language": self._fence.language,
                    "lines": list(self._fence.lines),
                    "open_text": self._fence.open_text,
                }
            ),
            "table": (
                None
                if self._table is None
                else {
                    "header": list(self._table.header),
                    "delimiter": list(self._table.delimiter),
                    "rows": [list(row) for row in self._table.rows],
                    "truncated": self._table.truncated,
                    "raw": list(self._table.raw),
                }
            ),
            "quote": (
                None
                if self._quote is None
                else {"depth": self._quote.depth, "lines": list(self._quote.lines)}
            ),
            "list": (
                None
                if self._list is None
                else {
                    "items": [
                        [depth, marker, text] for depth, marker, text in self._list.items
                    ],
                    "raw": list(self._list.raw),
                }
            ),
            "pending_bytes": self._pending_bytes,
            "overflow": self._overflow,
            "tail": self._tail,
        }

    @classmethod
    def from_state(cls, payload: object) -> _MarkdownParser:
        if not isinstance(payload, Mapping) or set(payload) != _PARSER_STATE_FIELDS:
            raise ValueError("markdown parser state fields are unexpected")
        parser = cls()
        parser._ordinal = _state_int(payload, "ordinal")
        occupied_raw = payload.get("occupied")
        if not isinstance(occupied_raw, list) or len(occupied_raw) > MAX_MARKDOWN_OCCUPIED_SLUGS:
            raise ValueError("markdown parser occupied slugs are invalid")
        occupied: dict[str, int] = {}
        for entry in occupied_raw:
            if (
                not isinstance(entry, list)
                or len(entry) != 2
                or not isinstance(entry[0], str)
                or not entry[0]
                or type(entry[1]) is not int
                or isinstance(entry[1], bool)
                or entry[1] < 1
            ):
                raise ValueError("markdown parser occupied slugs are invalid")
            occupied[entry[0]] = entry[1]
        parser._occupied = occupied
        paragraph = payload.get("paragraph")
        parser._paragraph = [] if paragraph is None else _state_str_list(payload, "paragraph")
        fence = _state_mapping(payload, "fence")
        table = _state_mapping(payload, "table")
        quote = _state_mapping(payload, "quote")
        listed = _state_mapping(payload, "list")
        open_count = sum(
            item is not None for item in (fence, table, quote, listed)
        )
        if open_count > 1 or (open_count == 1 and parser._paragraph):
            raise ValueError("markdown parser state has conflicting open constructs")
        if fence is not None:
            if set(fence) != {"char", "length", "language", "lines", "open_text"}:
                raise ValueError("markdown parser fence fields are unexpected")
            char = _state_str(fence, "char")
            length = _state_int(fence, "length")
            if char not in "`~" or length < 3:
                raise ValueError("markdown parser fence state is invalid")
            parser._fence = _FenceState(
                char,
                length,
                _state_str(fence, "language"),
                _state_str_list(fence, "lines"),
                _state_str(fence, "open_text"),
            )
        if table is not None:
            if set(table) != {"header", "delimiter", "rows", "truncated", "raw"}:
                raise ValueError("markdown parser table fields are unexpected")
            rows_raw = table.get("rows")
            if not isinstance(rows_raw, list) or any(
                not isinstance(row, list)
                or any(not isinstance(cell, str) for cell in row)
                for row in rows_raw
            ):
                raise ValueError("markdown parser table rows are invalid")
            parser._table = _TableState(
                tuple(_state_str_list(table, "header")),
                tuple(_state_str_list(table, "delimiter")),
                [tuple(row) for row in rows_raw],
                _state_bool(table, "truncated"),
                _state_str_list(table, "raw"),
            )
        if quote is not None:
            if set(quote) != {"depth", "lines"}:
                raise ValueError("markdown parser quote fields are unexpected")
            depth = _state_int(quote, "depth")
            if not 1 <= depth <= MAX_MARKDOWN_QUOTE_DEPTH:
                raise ValueError("markdown parser quote depth is invalid")
            parser._quote = _QuoteState(depth, _state_str_list(quote, "lines"))
        if listed is not None:
            if set(listed) != {"items", "raw"}:
                raise ValueError("markdown parser list fields are unexpected")
            items_raw = listed.get("items")
            if not isinstance(items_raw, list) or any(
                not isinstance(item, list)
                or len(item) != 3
                or type(item[0]) is not int
                or isinstance(item[0], bool)
                or not 1 <= item[0] <= MAX_MARKDOWN_LIST_DEPTH
                or not isinstance(item[1], str)
                or not isinstance(item[2], str)
                for item in items_raw
            ):
                raise ValueError("markdown parser list items are invalid")
            parser._list = _ListState(
                [(item[0], item[1], item[2]) for item in items_raw],
                _state_str_list(listed, "raw"),
            )
        parser._pending_bytes = _state_int(payload, "pending_bytes")
        parser._overflow = _state_bool(payload, "overflow")
        parser._tail = _state_str(payload, "tail")
        return parser

    def _feed_line(self, line: str) -> None:
        fence = self._fence
        if fence is not None:
            if _is_fence_close(line, fence):
                self._emit_fence()
            else:
                self._accept_line(fence.lines, line)
            self._flood_check()
            return
        if not line.strip():
            self._close_at_boundary()
            return
        quote = self._quote
        if quote is not None:
            if line.startswith(">"):
                content = line.lstrip(">")
                if content.startswith(" "):
                    content = content[1:]
                self._accept_line(quote.lines, content)
                self._flood_check()
                return
            self._emit_quote()
        listed = self._list
        if listed is not None:
            item = _parse_list_item(line)
            if item is not None:
                if self._accept_line(listed.raw, line):
                    listed.items.append(item)
                self._flood_check()
                return
            depth, marker, text = listed.items[-1]
            if self._accept_line(listed.raw, line):
                merged = text + " " + line.strip() if text else line.strip()
                listed.items[-1] = (depth, marker, merged)
            self._flood_check()
            return
        table = self._table
        if table is not None:
            if "|" in line:
                if self._accept_line(table.raw, line):
                    cells = _split_cells(line)
                    width = len(table.header)
                    if len(cells) > width:
                        cells = cells[:width]
                        table.truncated = True
                    while len(cells) < width:
                        cells.append("")
                    table.rows.append(tuple(cells))
                self._flood_check()
                return
            self._emit_table()
        opener = _parse_fence_open(line)
        if opener is not None:
            char, length, language = opener
            if self._paragraph:
                self._emit_paragraph()
            self._fence = _FenceState(char, length, language, [], line)
            self._pending_bytes = len(line.encode("utf-8")) + 1
            return
        heading = _parse_heading(line)
        if heading is not None:
            if self._paragraph:
                self._emit_paragraph()
            level, content = heading
            self._pending_bytes = len(line.encode("utf-8")) + 1
            self._emit(
                MarkdownBlockKind.HEADING,
                (content,),
                heading_level=level,
                slug=_heading_slug(content, self._occupied),
            )
            return
        if _is_thematic_break(line):
            if self._paragraph:
                self._emit_paragraph()
            self._pending_bytes = len(line.encode("utf-8")) + 1
            self._emit(MarkdownBlockKind.THEMATIC_BREAK, (line,))
            return
        if line.startswith(">"):
            if self._paragraph:
                self._emit_paragraph()
            depth = 0
            while depth < len(line) and line[depth] == ">":
                depth += 1
            depth = min(depth, MAX_MARKDOWN_QUOTE_DEPTH)
            content = line[depth:]
            if content.startswith(" "):
                content = content[1:]
            self._quote = _QuoteState(depth, [])
            self._accept_line(self._quote.lines, content)
            self._flood_check()
            return
        item = _parse_list_item(line)
        if item is not None:
            if self._paragraph:
                self._emit_paragraph()
            self._list = _ListState([item], [])
            self._accept_line(self._list.raw, line)
            self._flood_check()
            return
        if _is_table_delimiter(line):
            if self._paragraph and "|" in self._paragraph[-1]:
                header_line = self._paragraph.pop()
                header_bytes = len(header_line.encode("utf-8")) + 1
                if self._paragraph:
                    self._pending_bytes -= header_bytes
                    self._emit_paragraph()
                else:
                    self._pending_bytes = 0
                header = _parse_table_header(header_line)
                delimiter = tuple(_split_cells(line))
                self._table = _TableState(
                    header, delimiter, [], False, [header_line, line]
                )
                self._pending_bytes = header_bytes + len(line.encode("utf-8")) + 1
                self._flood_check()
                return
            if self._paragraph:
                self._emit_paragraph()
            self._pending_bytes = len(line.encode("utf-8")) + 1
            self._emit(MarkdownBlockKind.UNKNOWN, (line,))
            return
        self._accept_line(self._paragraph, line)
        self._flood_check()

    def _accept_line(self, store: list[str], line: str) -> bool:
        self._pending_bytes += len(line.encode("utf-8")) + 1
        if len(store) >= MAX_MARKDOWN_BLOCK_LINES:
            self._overflow = True
            return False
        store.append(line)
        return True

    def _close_at_boundary(self) -> None:
        if self._paragraph:
            self._emit_paragraph()
        if self._list is not None:
            self._emit_list()
        if self._quote is not None:
            self._emit_quote()
        if self._table is not None:
            self._emit_table()

    def _flood_check(self) -> None:
        if self._pending_bytes <= MAX_MARKDOWN_PENDING_BYTES:
            return
        self._overflow = True
        if self._fence is not None:
            self._emit_unterminated_fence()
        elif self._table is not None:
            self._emit_table()
        elif self._quote is not None:
            self._emit_quote()
        elif self._list is not None:
            self._emit_list()
        elif self._paragraph:
            self._emit_paragraph()

    def _emit(
        self,
        kind: MarkdownBlockKind,
        lines: tuple[str, ...],
        *,
        heading_level: int = 0,
        list_items: tuple[tuple[int, str, str], ...] = (),
        language: str = "",
        table_rows: tuple[tuple[str, ...], ...] = (),
        quote_depth: int = 0,
        slug: str = "",
    ) -> None:
        block = MarkdownBlock(
            ordinal=self._ordinal,
            kind=kind,
            lines=lines,
            heading_level=heading_level,
            list_items=list_items,
            language=language,
            table_rows=table_rows,
            truncated=self._overflow,
            slug=slug,
            byte_length=self._pending_bytes,
            quote_depth=quote_depth,
        )
        self._ordinal += 1
        self._emitted.append(block)
        self._pending_bytes = 0
        self._overflow = False

    def _emit_paragraph(self) -> None:
        if not self._paragraph:
            return
        lines = tuple(self._paragraph)
        self._paragraph = []
        self._emit(MarkdownBlockKind.PARAGRAPH, lines)

    def _emit_fence(self) -> None:
        fence = self._fence
        self._fence = None
        if fence is None:
            return
        self._emit(MarkdownBlockKind.CODE_FENCE, tuple(fence.lines), language=fence.language)

    def _emit_unterminated_fence(self) -> None:
        fence = self._fence
        self._fence = None
        if fence is None:
            return
        self._emit(
            MarkdownBlockKind.UNKNOWN, (fence.open_text, *fence.lines)
        )

    def _emit_table(self) -> None:
        table = self._table
        self._table = None
        if table is None:
            return
        if table.truncated:
            self._overflow = True
        self._emit(
            MarkdownBlockKind.TABLE,
            tuple(table.raw),
            table_rows=(table.header, table.delimiter, *table.rows),
        )

    def _emit_unterminated_table(self) -> None:
        table = self._table
        self._table = None
        if table is None:
            return
        self._emit(MarkdownBlockKind.UNKNOWN, tuple(table.raw))

    def _emit_quote(self) -> None:
        quote = self._quote
        self._quote = None
        if quote is None:
            return
        self._emit(
            MarkdownBlockKind.BLOCK_QUOTE,
            tuple(quote.lines),
            quote_depth=quote.depth,
        )

    def _emit_list(self) -> None:
        listed = self._list
        self._list = None
        if listed is None:
            return
        self._emit(
            MarkdownBlockKind.LIST,
            tuple(listed.raw),
            list_items=tuple(listed.items),
        )


def _block_to_json(block: MarkdownBlock) -> dict[str, object]:
    return {
        "ordinal": block.ordinal,
        "kind": block.kind.value,
        "lines": list(block.lines),
        "heading_level": block.heading_level,
        "list_items": [
            [depth, marker, text] for depth, marker, text in block.list_items
        ],
        "language": block.language,
        "table_rows": [list(row) for row in block.table_rows],
        "truncated": block.truncated,
        "slug": block.slug,
        "byte_length": block.byte_length,
        "quote_depth": block.quote_depth,
    }


def _block_from_json(payload: object) -> MarkdownBlock:
    if not isinstance(payload, Mapping) or set(payload) != _BLOCK_FIELDS:
        raise ValueError("markdown block fields are unexpected")
    kind_value = payload.get("kind")
    if not isinstance(kind_value, str):
        raise ValueError("markdown block kind must be a string")
    try:
        kind = MarkdownBlockKind(kind_value)
    except ValueError as error:
        raise ValueError("markdown block kind is unknown") from error
    lines_raw = payload.get("lines")
    items_raw = payload.get("list_items")
    rows_raw = payload.get("table_rows")
    if not isinstance(lines_raw, list) or any(
        not isinstance(line, str) for line in lines_raw
    ):
        raise ValueError("markdown block lines are invalid")
    if not isinstance(items_raw, list) or any(
        not isinstance(item, list)
        or len(item) != 3
        or type(item[0]) is not int
        or isinstance(item[0], bool)
        or item[0] < 1
        or item[0] > MAX_MARKDOWN_LIST_DEPTH
        or not isinstance(item[1], str)
        or not isinstance(item[2], str)
        for item in items_raw
    ):
        raise ValueError("markdown block list items are invalid")
    if not isinstance(rows_raw, list) or any(
        not isinstance(row, list)
        or any(not isinstance(cell, str) for cell in row)
        for row in rows_raw
    ):
        raise ValueError("markdown block table rows are invalid")
    heading_level = payload.get("heading_level")
    quote_depth = payload.get("quote_depth")
    byte_length = payload.get("byte_length")
    for name, value in (("heading_level", heading_level), ("quote_depth", quote_depth)):
        if type(value) is not int or isinstance(value, bool) or not 0 <= value <= 8:
            raise ValueError(f"markdown block field {name!r} is invalid")
    if type(heading_level) is not int or isinstance(heading_level, bool):
        raise ValueError("markdown block field 'heading_level' is invalid")
    if type(quote_depth) is not int or isinstance(quote_depth, bool):
        raise ValueError("markdown block field 'quote_depth' is invalid")
    if heading_level > MAX_MARKDOWN_HEADING_LEVEL:
        raise ValueError("markdown block heading level is invalid")
    if type(byte_length) is not int or isinstance(byte_length, bool) or byte_length < 0:
        raise ValueError("markdown block byte length is invalid")
    ordinal = payload.get("ordinal")
    language = payload.get("language")
    slug = payload.get("slug")
    truncated = payload.get("truncated")
    if not (
        type(ordinal) is int
        and not isinstance(ordinal, bool)
        and isinstance(language, str)
        and isinstance(slug, str)
        and isinstance(truncated, bool)
    ):
        raise ValueError("markdown block record is invalid")
    try:
        return MarkdownBlock(
            ordinal=ordinal,
            kind=kind,
            lines=tuple(lines_raw),
            heading_level=heading_level,
            list_items=tuple(
                (item[0], item[1], item[2]) for item in items_raw
            ),
            language=language,
            table_rows=tuple(tuple(row) for row in rows_raw),
            truncated=truncated,
            slug=slug,
            byte_length=byte_length,
            quote_depth=quote_depth,
        )
    except ArgumentError as error:
        raise ValueError("markdown block record is invalid") from error


def parse_markdown_append(payload: object = None) -> dict[str, object]:
    """Widget-worker entry point: continue one markdown parse off-thread."""

    if not isinstance(payload, Mapping):
        raise ValueError("markdown worker payload must be an object")
    state = payload.get("pending")
    text = payload.get("text")
    if state is not None and not isinstance(state, Mapping):
        raise ValueError("markdown worker payload state is invalid")
    if not isinstance(text, str):
        raise ValueError("markdown worker payload text must be a string")
    parser = _MarkdownParser.from_state(state) if state is not None else _MarkdownParser()
    parser.feed(text)
    blocks = parser.drain()
    return {
        "state": parser.to_state(),
        "blocks": [_block_to_json(block) for block in blocks],
    }


def _parse_worker_result(result: object) -> tuple[_MarkdownParser, list[MarkdownBlock]]:
    if not isinstance(result, Mapping) or set(result) != {"state", "blocks"}:
        raise ValueError("markdown worker result fields are unexpected")
    raw_blocks = result.get("blocks")
    if not isinstance(raw_blocks, list):
        raise ValueError("markdown worker result blocks are invalid")
    blocks: list[MarkdownBlock] = []
    previous = -1
    for item in raw_blocks:
        block = _block_from_json(item)
        if block.ordinal <= previous:
            raise ValueError("markdown worker result block ordinals are unordered")
        previous = block.ordinal
    blocks.extend(_block_from_json(item) for item in raw_blocks)
    parser = _MarkdownParser.from_state(result.get("state"))
    return parser, blocks


_WORKER_FUNCTION_NAME = (
    f"{parse_markdown_append.__module__}.{parse_markdown_append.__qualname__}"
)


# ---------------------------------------------------------------------------
# Renderers (WID-045). Each takes one MarkdownBlock and returns rendered
# lines; the registry binds kinds and highlight languages to renderer
# NAMES, resolved at registration so a missing name is a typed failure.
# ---------------------------------------------------------------------------

_SPAN_ATTR_PARTS_BY_STYLE: dict[Attr, str] = dict(_SPAN_ATTR_PARTS)


def _coerce_rendered(produced: object) -> list[_RenderedLine] | None:
    """Coerce one renderer product into rendered lines, or None."""
    if isinstance(produced, _RenderedLine):
        return [produced]
    if isinstance(produced, str):
        return [_RenderedLine(produced, ())]
    if not isinstance(produced, Sequence):
        return None
    lines: list[_RenderedLine] = []
    for item in produced:
        if isinstance(item, _RenderedLine):
            lines.append(item)
        elif isinstance(item, str):
            lines.append(_RenderedLine(item, ()))
        else:
            return None
    return lines


def _head_truncate(
    rendered: list[_RenderedLine], budget: int
) -> list[_RenderedLine]:
    """Keep the head of one block under its byte budget, then mark the cut."""
    kept: list[_RenderedLine] = []
    used = 0
    for item in rendered:
        if used >= budget:
            break
        kept.append(item)
        used += len(item.markup.encode("utf-8")) + 1
    kept.append(_RenderedLine(MARKDOWN_HEAD_TRUNCATED_MARKER, ()))
    return kept


def _render_heading(block: MarkdownBlock) -> list[_RenderedLine]:
    level = min(max(block.heading_level, 1), MAX_MARKDOWN_HEADING_LEVEL)
    if not block.lines:
        return [_RenderedLine("#" * level, ())]
    markup, links = _inline_to_markup(block.lines[0])
    return [_RenderedLine("#" * level + " " + f"[md.bold]{markup}[/]", links)]


def _render_paragraph(block: MarkdownBlock) -> list[_RenderedLine]:
    return [_RenderedLine(*_inline_to_markup(line)) for line in block.lines]


def _render_list(block: MarkdownBlock) -> list[_RenderedLine]:
    if not block.list_items:
        return [_RenderedLine(_escape_markup(line), ()) for line in block.lines]
    lines: list[_RenderedLine] = []
    for depth, marker, text in block.list_items:
        clamped = min(max(depth, 1), MAX_MARKDOWN_LIST_DEPTH)
        markup, links = _inline_to_markup(text)
        lines.append(
            _RenderedLine("  " * (clamped - 1) + f"{marker} {markup}", links)
        )
    return lines


def _render_quote(block: MarkdownBlock) -> list[_RenderedLine]:
    prefix = ">" * min(max(block.quote_depth, 1), MAX_MARKDOWN_QUOTE_DEPTH) + " "
    lines: list[_RenderedLine] = []
    for line in block.lines:
        markup, links = _inline_to_markup(line)
        lines.append(_RenderedLine(prefix + markup, links))
    return lines


def _render_code_fence(block: MarkdownBlock) -> list[_RenderedLine]:
    language = block.language
    adapter = _DEFAULT_REGISTRY.adapter(language) if language else None
    if adapter is not None:
        try:
            produced = adapter[1](block)
        except Exception:
            produced = None
        lines = None if produced is None else _coerce_rendered(produced)
        if lines is not None:
            return lines
    info = "```" + _escape_markup(language) if language else "```"
    if language and adapter is None:
        info += MARKDOWN_UNHIGHLIGHTED_SUFFIX
    lines = [_RenderedLine(info, ())]
    lines.extend(_RenderedLine(_escape_markup(raw), ()) for raw in block.lines)
    return lines


def _render_table(block: MarkdownBlock) -> list[_RenderedLine]:
    rows = block.table_rows
    if not rows:
        return [_RenderedLine(_escape_markup(line), ()) for line in block.lines]
    lines: list[_RenderedLine] = []
    header_cells: list[str] = []
    header_links: list[tuple[str, str]] = []
    for cell in rows[0]:
        markup, header_cell_links = _inline_to_markup(cell)
        header_cells.append(markup)
        header_links.extend(header_cell_links)
    lines.append(
        _RenderedLine("| " + " | ".join(header_cells) + " |", tuple(header_links))
    )
    if len(rows) > 1:
        lines.append(
            _RenderedLine(
                "| "
                + " | ".join(_escape_markup(cell) for cell in rows[1])
                + " |",
                (),
            )
        )
    for row in rows[2:]:
        cells: list[str] = []
        links: list[tuple[str, str]] = []
        for cell in row:
            markup, cell_links = _inline_to_markup(cell)
            cells.append(markup)
            links.extend(cell_links)
        lines.append(_RenderedLine("| " + " | ".join(cells) + " |", tuple(links)))
    return lines


def _render_thematic_break(block: MarkdownBlock) -> list[_RenderedLine]:
    return [_RenderedLine(_escape_markup(line), ()) for line in block.lines]


def _render_unknown(block: MarkdownBlock) -> list[_RenderedLine]:
    return [
        _RenderedLine(MARKDOWN_UNKNOWN_PREFIX + _escape_markup(line), ())
        for line in block.lines
    ]


_fallback_lines = _render_unknown


# ---------------------------------------------------------------------------
# Registry (WID-045).
# ---------------------------------------------------------------------------

_RENDERER_NAME_CHARACTERS = "abcdefghijklmnopqrstuvwxyz0123456789-"


def _is_valid_renderer_name(name: str) -> bool:
    if not name or len(name) > MAX_MARKDOWN_LANGUAGE_BYTES:
        return False
    return all(character in _RENDERER_NAME_CHARACTERS for character in name)


def _normalize_language(language: str) -> str | None:
    """Mirror the registration key shape: stripped, lowered, at most 64 bytes."""
    normalized = language.strip().lower()
    if not normalized or len(normalized.encode("utf-8")) > MAX_MARKDOWN_LANGUAGE_BYTES:
        return None
    return normalized


def _callable_origin(function: object) -> str:
    module = getattr(function, "__module__", None)
    qualified = getattr(function, "__qualname__", None)
    if isinstance(module, str) and isinstance(qualified, str):
        return f"{module}.{qualified}"
    return type(function).__name__


class MarkdownBlockRegistry:
    """Bounded registry of named renderers, kind bindings, and adapters.

    Renderers take one ``MarkdownBlock`` and produce rendered lines. Block
    kinds and fenced-code languages bind to renderer *names*, resolved
    at registration, so an unresolved name is a typed argument failure
    and a missing adapter degrades to plain text, never a lost frame.
    """

    def __init__(self) -> None:
        self._renderers: dict[str, tuple[Callable[[MarkdownBlock], object], str]] = {}
        self._bindings: dict[MarkdownBlockKind, tuple[str, int]] = {}
        self._adapters: dict[str, str] = {}

    def register_renderer(
        self,
        name: str,
        *,
        render: Callable[[MarkdownBlock], object],
        override_existing: bool = False,
    ) -> MarkdownRegistryResult:
        if type(name) is not str:
            raise _markdown_argument(
                "markdown renderer name must be a string",
                "name",
                _REGISTRY_SOURCE,
            )
        if not callable(render):
            raise _markdown_argument(
                "markdown renderer must be callable",
                "render",
                _REGISTRY_SOURCE,
            )
        if not _is_valid_renderer_name(name):
            return MarkdownRegistryResult(
                False,
                f"markdown.renderer.invalid-name: {name!r} must be lowercase "
                "letters, digits, or hyphens (64 bytes maximum)",
            )
        existing = self._renderers.get(name)
        origin = _callable_origin(render)
        if existing is not None and not override_existing:
            return MarkdownRegistryResult(
                False,
                f"markdown.renderer.duplicate: {name!r} is already registered "
                f"(existing origin {existing[1]!r}, "
                f"incoming origin {origin!r})",
            )
        if existing is None and len(self._renderers) >= MAX_MARKDOWN_RENDERERS:
            return MarkdownRegistryResult(
                False,
                f"markdown.renderer.full: renderer table is full "
                f"({MAX_MARKDOWN_RENDERERS} entries)",
            )
        self._renderers[name] = (render, origin)
        if existing is not None:
            return MarkdownRegistryResult(
                True,
                f"markdown.renderer.override: {name!r} registration replaced "
                f"(existing origin {existing[1]!r}, "
                f"incoming origin {origin!r})",
            )
        return MarkdownRegistryResult(True)

    def register_block(
        self,
        kind: MarkdownBlockKind,
        *,
        renderer: str,
        max_bytes: int = DEFAULT_MARKDOWN_BLOCK_BYTES,
        override_existing: bool = False,
    ) -> MarkdownRegistryResult:
        if not isinstance(kind, MarkdownBlockKind):
            raise _markdown_argument(
                "markdown block kind must be a MarkdownBlockKind",
                "kind",
                _REGISTRY_SOURCE,
            )
        if type(renderer) is not str:
            raise _markdown_argument(
                "markdown block renderer must be a registered name",
                "renderer",
                _REGISTRY_SOURCE,
            )
        entry = self._renderers.get(renderer)
        if entry is None:
            raise _markdown_argument(
                f"markdown block renderer {renderer!r} is not registered",
                "renderer",
                _REGISTRY_SOURCE,
            )
        if (
            type(max_bytes) is not int
            or isinstance(max_bytes, bool)
            or not MIN_MARKDOWN_BLOCK_BYTES <= max_bytes <= MAX_MARKDOWN_BLOCK_BYTES
        ):
            raise _markdown_argument(
                "markdown block byte cap is outside its supported range",
                "max_bytes",
                _REGISTRY_SOURCE,
            )
        existing = self._bindings.get(kind)
        if existing is not None and not override_existing:
            return MarkdownRegistryResult(
                False,
                f"markdown.block.duplicate: {kind.value!r} is already bound "
                f"(existing origin {self._renderers[existing[0]][1]!r}, "
                f"incoming origin {entry[1]!r})",
            )
        self._bindings[kind] = (renderer, max_bytes)
        if existing is not None:
            return MarkdownRegistryResult(
                True,
                f"markdown.block.override: {kind.value!r} binding replaced "
                f"(existing renderer {existing[0]!r}, "
                f"incoming renderer {renderer!r})",
            )
        return MarkdownRegistryResult(True)

    def register_highlight_adapter(
        self,
        language: str,
        *,
        renderer: str,
        override_existing: bool = False,
    ) -> MarkdownRegistryResult:
        if type(language) is not str:
            raise _markdown_argument(
                "markdown highlight adapter language must be a string",
                "language",
                _REGISTRY_SOURCE,
            )
        if type(renderer) is not str:
            raise _markdown_argument(
                "markdown highlight adapter renderer must be a registered name",
                "renderer",
                _REGISTRY_SOURCE,
            )
        normalized = _normalize_language(language)
        if normalized is None:
            raise _markdown_argument(
                "markdown highlight adapter language is outside its "
                "supported range",
                "language",
                _REGISTRY_SOURCE,
            )
        entry = self._renderers.get(renderer)
        if entry is None:
            raise _markdown_argument(
                f"markdown highlight adapter renderer {renderer!r} "
                "is not registered",
                "renderer",
                _REGISTRY_SOURCE,
            )
        existing = self._adapters.get(normalized)
        if existing is not None and not override_existing:
            return MarkdownRegistryResult(
                False,
                f"markdown.adapter.duplicate: {normalized!r} is already "
                f"registered (existing origin "
                f"{self._renderers[existing][1]!r}, "
                f"incoming origin {entry[1]!r})",
            )
        if existing is None and len(self._adapters) >= MAX_MARKDOWN_HIGHLIGHT_ADAPTERS:
            return MarkdownRegistryResult(
                False,
                f"markdown.adapter.full: highlight adapter table is full "
                f"({MAX_MARKDOWN_HIGHLIGHT_ADAPTERS} entries)",
            )
        self._adapters[normalized] = renderer
        if existing is not None:
            return MarkdownRegistryResult(
                True,
                f"markdown.adapter.override: {normalized!r} adapter replaced "
                f"(existing renderer {existing!r}, "
                f"incoming renderer {renderer!r})",
            )
        return MarkdownRegistryResult(True)

    def renderer(
        self, name: str
    ) -> tuple[Callable[[MarkdownBlock], object], str] | None:
        if type(name) is not str:
            raise _markdown_argument(
                "markdown renderer name must be a string",
                "name",
                _REGISTRY_SOURCE,
            )
        return self._renderers.get(name)

    def binding(self, kind: MarkdownBlockKind) -> tuple[str, int] | None:
        if not isinstance(kind, MarkdownBlockKind):
            raise _markdown_argument(
                "markdown block kind must be a MarkdownBlockKind",
                "kind",
                _REGISTRY_SOURCE,
            )
        return self._bindings.get(kind)

    def adapter(
        self, language: str
    ) -> tuple[str, Callable[[MarkdownBlock], object], str] | None:
        if type(language) is not str:
            raise _markdown_argument(
                "markdown highlight adapter language must be a string",
                "language",
                _REGISTRY_SOURCE,
            )
        normalized = _normalize_language(language)
        if normalized is None:
            return None
        name = self._adapters.get(normalized)
        if name is None:
            return None
        entry = self._renderers.get(name)
        if entry is None:
            return None
        return (name, entry[0], entry[1])

    def max_bytes(self, kind: MarkdownBlockKind) -> int:
        if not isinstance(kind, MarkdownBlockKind):
            raise _markdown_argument(
                "markdown block kind must be a MarkdownBlockKind",
                "kind",
                _REGISTRY_SOURCE,
            )
        bound = self._bindings.get(kind)
        return bound[1] if bound is not None else DEFAULT_MARKDOWN_BLOCK_BYTES


_DEFAULT_REGISTRY = MarkdownBlockRegistry()

_BUILTIN_RENDERERS: tuple[
    tuple[str, Callable[[MarkdownBlock], object], MarkdownBlockKind], ...
] = (
    ("heading", _render_heading, MarkdownBlockKind.HEADING),
    ("paragraph", _render_paragraph, MarkdownBlockKind.PARAGRAPH),
    ("list", _render_list, MarkdownBlockKind.LIST),
    ("code-fence", _render_code_fence, MarkdownBlockKind.CODE_FENCE),
    ("block-quote", _render_quote, MarkdownBlockKind.BLOCK_QUOTE),
    ("table", _render_table, MarkdownBlockKind.TABLE),
    ("thematic-break", _render_thematic_break, MarkdownBlockKind.THEMATIC_BREAK),
    ("unknown", _render_unknown, MarkdownBlockKind.UNKNOWN),
)

for _renderer_name, _renderer_fn, _renderer_kind in _BUILTIN_RENDERERS:
    _DEFAULT_REGISTRY.register_renderer(
        _renderer_name, render=_renderer_fn, override_existing=True
    )
    _DEFAULT_REGISTRY.register_block(
        _renderer_kind, renderer=_renderer_name, override_existing=True
    )


def _registry_target(registry: object) -> MarkdownBlockRegistry:
    if registry is None:
        return _DEFAULT_REGISTRY
    if not isinstance(registry, MarkdownBlockRegistry):
        raise _markdown_argument(
            "markdown registry must be a MarkdownBlockRegistry",
            "registry",
            _REGISTRY_SOURCE,
        )
    return registry


def register_markdown_renderer(
    name: str,
    *,
    render: Callable[[MarkdownBlock], object],
    override_existing: bool = False,
    registry: MarkdownBlockRegistry | None = None,
) -> MarkdownRegistryResult:
    """Register one named block renderer (AVUI-WID-045)."""
    return _registry_target(registry).register_renderer(
        name, render=render, override_existing=override_existing
    )


def register_markdown_block(
    kind: MarkdownBlockKind,
    *,
    renderer: str,
    max_bytes: int = DEFAULT_MARKDOWN_BLOCK_BYTES,
    override_existing: bool = False,
    registry: MarkdownBlockRegistry | None = None,
) -> MarkdownRegistryResult:
    """Bind one block kind to a registered renderer name (AVUI-WID-045)."""
    return _registry_target(registry).register_block(
        kind,
        renderer=renderer,
        max_bytes=max_bytes,
        override_existing=override_existing,
    )


def register_markdown_highlight_adapter(
    language: str,
    *,
    renderer: str,
    override_existing: bool = False,
    registry: MarkdownBlockRegistry | None = None,
) -> MarkdownRegistryResult:
    """Bind one fenced-code language to a renderer name (AVUI-WID-045)."""
    return _registry_target(registry).register_highlight_adapter(
        language,
        renderer=renderer,
        override_existing=override_existing,
    )


# ---------------------------------------------------------------------------
# Widget (AVUI-WID-044).
# ---------------------------------------------------------------------------

def _markdown_command_error(action: str, detail: str) -> str:
    return f"markdown-view.{action}: {detail}"


def _markdown_widget_config(config: WidgetConfig) -> WidgetConfig:
    if not isinstance(config, WidgetConfig):
        raise _markdown_argument(
            "MarkdownView requires a WidgetConfig",
            "config",
            "avui.widgets.MarkdownView",
        )
    return replace(
        config,
        type_name="MarkdownView" if config.type_name == "Widget" else config.type_name,
        style_role=config.style_role or "markdown-view",
        focusable=True,
    )


def _normalize_max_blocks(value: int) -> int:
    return min(max(value, MIN_MARKDOWN_BLOCKS), MAX_MARKDOWN_BLOCKS)


def _normalize_highlight_theme(value: str) -> str:
    return _bounded_grapheme_bytes(value, MAX_MARKDOWN_HIGHLIGHT_THEME_BYTES)


class MarkdownView(TextView):
    """Bounded block-projected read-only markdown (AVUI-WID-044).

    The view owns its buffer and projects parsed blocks into it as plain
    text plus style decorations; it never re-parses the document on
    append (the parser tail-state carries across feeds, on-thread or in
    the widget-worker facility). Links are inert text: activation
    emits a ``markdown.link_activated`` intent only, and no URL is
    ever opened by the view itself.
    """

    def __init__(self, config: WidgetConfig, buffer: TextBuffer | None = None) -> None:
        if buffer is not None:
            raise _markdown_argument(
                "markdown view manages its own buffer",
                "buffer",
                "avui.widgets.MarkdownView",
            )
        super().__init__(
            _markdown_widget_config(config),
            TextBuffer(
                TextBufferConfig(
                    max_lines=min(
                        _MAX_TEXT_BUFFER_LINES,
                        DEFAULT_MARKDOWN_BLOCKS
                        * (MAX_MARKDOWN_BLOCK_LINES + 2)
                        + 2,
                    ),
                    max_line_bytes=DEFAULT_TEXT_LINE_BYTES,
                )
            ),
        )
        self.set_follow(True)

        host = self.properties
        self._max_blocks = Property(
            host,
            "max_blocks",
            PropertyDeclaration(
                int,
                DEFAULT_MARKDOWN_BLOCKS,
                normalize=_normalize_max_blocks,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._toc = Property(
            host,
            "toc",
            PropertyDeclaration(
                bool,
                False,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._anchors = Property(
            host,
            "anchors",
            PropertyDeclaration(
                bool,
                True,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._highlight_theme = Property(
            host,
            "highlight_theme",
            PropertyDeclaration(
                str,
                "",
                normalize=_normalize_highlight_theme,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._max_blocks.add_observer(self._max_blocks_changed)

        self._registry = _DEFAULT_REGISTRY
        self._parser = _MarkdownParser()
        self._blocks: deque[_ProjectedBlock] = deque()
        self._truncated_blocks = 0
        self._links: list[MarkdownLink] = []
        self._link_ordinal = 0
        self._markup_diagnostics: list[str] = []
        self._render_failures = 0
        self._marker_line_id: int | None = None
        self._worker_facility: WidgetWorkerFacility | None = None
        self._pending_text = ""
        self._submitted_text = ""
        self._worker_busy = False
        self._worker_task_id = 0
        self._worker_generation = 0

    # -- properties ------------------------------------------------------

    @property
    def max_blocks(self) -> int:
        return self._max_blocks.get()

    def set_max_blocks(self, value: int) -> bool:
        if type(value) is not int or isinstance(value, bool):
            raise self._public_argument_failure(
                "set_max_blocks",
                "value",
                "markdown view block bound must be an integer",
            )
        return self._max_blocks.set(value)

    def _max_blocks_changed(self, old: int, new: int) -> None:
        evicted = 0
        while len(self._blocks) > new:
            self._blocks.popleft()
            evicted += 1
        if evicted:
            self._truncated_blocks += evicted
            self._rebuild_projection()

    @property
    def toc(self) -> bool:
        return self._toc.get()

    def set_toc(self, value: bool) -> bool:
        if type(value) is not bool:
            raise self._public_argument_failure(
                "set_toc",
                "value",
                "markdown view toc flag must be a boolean",
            )
        return self._toc.set(value)

    @property
    def anchors(self) -> bool:
        return self._anchors.get()

    def set_anchors(self, value: bool) -> bool:
        if type(value) is not bool:
            raise self._public_argument_failure(
                "set_anchors",
                "value",
                "markdown view anchor flag must be a boolean",
            )
        return self._anchors.set(value)

    @property
    def highlight_theme(self) -> str:
        return self._highlight_theme.get()

    def set_highlight_theme(self, value: str) -> bool:
        if not isinstance(value, str):
            raise self._public_argument_failure(
                "set_highlight_theme",
                "value",
                "markdown view highlight theme must be a string",
            )
        return self._highlight_theme.set(value)

    @property
    def links(self) -> tuple[MarkdownLink, ...]:
        return tuple(self._links)

    @property
    def toc_entries(self) -> tuple[MarkdownTocEntry, ...]:
        if not self._toc.get():
            return ()
        entries: list[MarkdownTocEntry] = []
        for projected in self._blocks:
            block = projected.block
            if block.kind is not MarkdownBlockKind.HEADING:
                continue
            entries.append(
                MarkdownTocEntry(
                    block.ordinal,
                    min(max(block.heading_level, 1), MAX_MARKDOWN_HEADING_LEVEL),
                    block.lines[0] if block.lines else "",
                    block.slug,
                )
            )
            if len(entries) >= MAX_MARKDOWN_TOC_ENTRIES:
                break
        return tuple(entries)

    @property
    def toc_truncated(self) -> int:
        if not self._toc.get():
            return 0
        retained = sum(
            1
            for projected in self._blocks
            if projected.block.kind is MarkdownBlockKind.HEADING
        )
        return max(0, retained - MAX_MARKDOWN_TOC_ENTRIES)

    # -- public markdown surface -----------------------------------------

    def append_markdown(self, *, text: str) -> None:
        """Append one streamed markdown chunk without re-parsing the past."""
        if not isinstance(text, str):
            raise self._public_argument_failure(
                "append_markdown",
                "text",
                "markdown view append requires text",
            )
        if not text:
            return
        if self._worker_facility is None:
            self._parser.feed(text)
            self._apply_blocks(self._parser.drain())
            return
        self._pending_text += text
        self._drain_worker()

    def finish_markdown(self) -> None:
        """Close the stream: flush the retained tail into blocks."""
        self._reclaim_submitted()
        if self._pending_text:
            pending, self._pending_text = self._pending_text, ""
            self._parser.feed(pending)
        self._apply_blocks(self._parser.finish())

    def set_markdown(self, text: str) -> None:
        """Replace the whole document from one text."""
        if not isinstance(text, str):
            raise self._public_argument_failure(
                "set_markdown",
                "text",
                "markdown view requires text",
            )
        self._reclaim_submitted()
        self._pending_text = ""
        self._parser = _MarkdownParser()
        self._blocks.clear()
        self._truncated_blocks = 0
        self._links = []
        self._link_ordinal = 0
        self._markup_diagnostics = []
        self._render_failures = 0
        self._marker_line_id = None
        self.set_text("")
        if text:
            self.append_markdown(text=text)

    def goto_anchor(self, slug: str) -> bool:
        """Scroll to the first retained heading carrying this slug."""
        if not isinstance(slug, str):
            raise self._public_argument_failure(
                "goto_anchor",
                "slug",
                "markdown view anchor must be a string",
            )
        if not self._anchors.get():
            self._diagnose("markdown-view.goto_anchor: anchors are disabled")
            return False
        for projected in self._blocks:
            block = projected.block
            if block.kind is not MarkdownBlockKind.HEADING or block.slug != slug:
                continue
            if not projected.line_ids:
                continue
            if self.buffer.find_line(projected.line_ids[0]) is None:
                continue
            if self.scroll_to_anchor(
                {"lineId": projected.line_ids[0], "wrapRow": 0}
            ):
                return True
        self._diagnose(
            f"markdown-view.goto_anchor: anchor {slug!r} is not retained"
        )
        return False

    def activate_link(self, ordinal: int | None = None) -> bool:
        """Emit one ``markdown.link_activated`` intent; never open URLs."""
        if ordinal is not None and (
            type(ordinal) is not int or isinstance(ordinal, bool)
        ):
            raise self._public_argument_failure(
                "activate_link",
                "ordinal",
                "markdown link ordinal must be an integer",
            )
        buffer = self.buffer
        live: list[tuple[int, MarkdownLink]] = []
        for link in self._links:
            index = buffer.find_line(link.line_id)
            if index is not None:
                live.append((index, link))
        selected: MarkdownLink | None = None
        if ordinal is None:
            top = self.scroll_line
            for index, link in live:
                if index >= top:
                    selected = link
                    break
            if selected is None and live:
                selected = live[-1][1]
        else:
            for _index, link in live:
                if link.ordinal == ordinal:
                    selected = link
                    break
        if selected is None:
            return False
        self.emit_event(
            "markdown.link_activated",
            {
                "ordinal": selected.ordinal,
                "url": selected.url,
                "line_id": selected.line_id,
            },
        )
        return True

    # -- projection ------------------------------------------------------

    def _note_markup_diagnostic(self, code: str, message: str) -> None:
        self._markup_diagnostics.append(f"{code}: {message}")
        if len(self._markup_diagnostics) > MAX_MARKDOWN_DIAGNOSTICS:
            self._markup_diagnostics = self._markup_diagnostics[
                -MAX_MARKDOWN_DIAGNOSTICS:
            ]

    def _render_block_lines(self, block: MarkdownBlock) -> list[_RenderedLine]:
        registry = self._registry
        render: Callable[[MarkdownBlock], object] | None = None
        bound = registry.binding(block.kind)
        if bound is not None:
            entry = registry.renderer(bound[0])
            if entry is not None:
                render = entry[0]
        if render is not None:
            try:
                produced = render(block)
            except Exception:
                produced = None
            if produced is not None:
                lines = _coerce_rendered(produced)
                if lines is not None:
                    return lines
        self._render_failures += 1
        return _fallback_lines(block)

    def _project_block(self, block: MarkdownBlock) -> _ProjectedBlock:
        budget = self._registry.max_bytes(block.kind)
        rendered = self._render_block_lines(block)
        if block.truncated or block.byte_length > budget:
            rendered = _head_truncate(rendered, budget)
        lines: list[_ProjectedLine] = []
        for item in rendered:
            result = parse_markup(item.markup, _TOKEN_TABLE)
            for diagnostic in result.diagnostics:
                self._note_markup_diagnostic(diagnostic.code, diagnostic.message)
            text = result.text
            offsets = tuple(
                cluster.byte_offset for cluster in grapheme_clusters(text)
            )
            spans: list[TextDecorationSpan] = []
            for span in result.spans:
                part = _SPAN_ATTR_PARTS_BY_STYLE.get(span.style.attrs)
                if part is None:
                    continue
                begin = bisect_left(offsets, span.start)
                end = bisect_left(offsets, span.end)
                if begin >= end:
                    continue
                spans.append(TextDecorationSpan(begin, end, part))
            spans = spans[:MAX_TEXT_DECORATION_SPANS_PER_LINE]
            link_spans = sum(
                1 for candidate in spans if candidate.style_part == "md-link"
            )
            drafts: list[tuple[int, str, str]] = []
            if item.links and len(item.links) == link_spans:
                for label, url in item.links:
                    drafts.append((self._link_ordinal, label, url))
                    self._link_ordinal += 1
            lines.append(_ProjectedLine(text, tuple(spans), tuple(drafts)))
        return _ProjectedBlock(block, tuple(lines), [])

    def _apply_blocks(self, blocks: Sequence[MarkdownBlock]) -> None:
        if not blocks:
            return
        projected = [self._project_block(block) for block in blocks]
        self._blocks.extend(projected)
        evicted = 0
        evicted_line_ids: list[int] = []
        while len(self._blocks) > self._max_blocks.get():
            dropped = self._blocks.popleft()
            evicted += 1
            evicted_line_ids.extend(dropped.line_ids)
        if evicted:
            for line_id in evicted_line_ids:
                self._line_decorations.pop(line_id, None)
            was_truncated = self._truncated_blocks > 0
            self._truncated_blocks += evicted
            if not was_truncated or self._marker_line_id is None:
                self._rebuild_projection()
                return
            self._refresh_truncation_marker(evicted_line_ids)
        for item in projected:
            self._append_projection(item)

    def _append_projection(self, projected: _ProjectedBlock) -> None:
        texts = [line.text for line in projected.lines]
        if not texts:
            return
        self.append_bytes("\n".join(texts) + "\n")
        buffer = self.buffer
        count = len(texts)
        base = buffer.size - 1 - count
        ids = [buffer.line(base + offset).id for offset in range(count)]
        projected.line_ids = ids
        line_class = f"md-{projected.block.kind.value}"
        added = False
        for offset, line in enumerate(projected.lines):
            line_id = ids[offset]
            if line.spans:
                self._line_decorations[line_id] = TextLineDecoration(
                    line_id, line_class, line.spans
                )
                added = True
            for ordinal, label, url in line.link_drafts:
                self._links.append(MarkdownLink(ordinal, label, url, line_id))
                added = True
        if len(self._links) > MAX_MARKDOWN_LINKS:
            self._links = self._links[-MAX_MARKDOWN_LINKS:]
        if added:
            self.mark_invalidated(InvalidationClass.STYLE)

    def _rebuild_projection(self) -> None:
        marker = (
            f"↑ {self._truncated_blocks} blocks truncated"
            if self._truncated_blocks
            else ""
        )
        pieces: list[str] = []
        flattened: list[str] = []
        if marker:
            pieces.append(marker)
            flattened.append(marker)
        entries: list[tuple[_ProjectedBlock, int]] = []
        for projected in self._blocks:
            texts = [line.text for line in projected.lines]
            if not texts:
                projected.line_ids = []
                continue
            entries.append((projected, len(flattened)))
            flattened.extend(texts)
            pieces.append("\n".join(texts))
        self.set_text(("\n".join(pieces) + "\n") if pieces else "")
        self._marker_line_id = self.buffer.line(0).id if marker else None

        buffer = self.buffer
        closed = buffer.size - 1
        dropped = max(0, len(flattened) - closed)
        decorations: list[TextLineDecoration] = []
        links: list[MarkdownLink] = []
        for projected, first_position in entries:
            count = len(projected.lines)
            lost = 0
            if first_position < dropped:
                lost = min(count, dropped - first_position)
            remaining = count - lost
            if remaining <= 0:
                projected.line_ids = []
                continue
            start = first_position + lost - dropped
            ids = [buffer.line(start + offset).id for offset in range(remaining)]
            projected.line_ids = ids
            line_class = f"md-{projected.block.kind.value}"
            for offset, line in enumerate(projected.lines):
                if offset < lost:
                    continue
                line_id = ids[offset - lost]
                if line.spans:
                    decorations.append(
                        TextLineDecoration(line_id, line_class, line.spans)
                    )
                for ordinal, label, url in line.link_drafts:
                    links.append(MarkdownLink(ordinal, label, url, line_id))
        if len(decorations) > MAX_TEXT_LINE_DECORATIONS:
            decorations = decorations[-MAX_TEXT_LINE_DECORATIONS:]
        if len(links) > MAX_MARKDOWN_LINKS:
            links = links[-MAX_MARKDOWN_LINKS:]
        self._links = links
        self.set_line_decorations(decorations)

    def _refresh_truncation_marker(
        self, evicted_line_ids: Sequence[int]
    ) -> None:
        """Refresh the head marker in place, erasing freshly evicted lines.

        The evicted block's live lines sit directly after the marker, so one
        ``replace`` spanning marker..last-evicted rewrites the marker text and
        erases the evicted lines while keeping the marker's identity stable.
        """
        buffer = self.buffer
        marker_id = self._marker_line_id
        if marker_id is None:
            self._rebuild_projection()
            return
        marker_index = buffer.find_line(marker_id)
        if marker_index is None:
            self._rebuild_projection()
            return
        end_id: int = marker_id
        if evicted_line_ids:
            last_id = evicted_line_ids[-1]
            last_index = buffer.find_line(last_id)
            if last_index is None or last_index <= marker_index:
                self._rebuild_projection()
                return
            end_id = last_id
        end_index = buffer.find_line(end_id)
        assert end_index is not None
        end_text = buffer.plain_line(end_index)
        buffer.replace(
            TextBufferPoint(marker_id, 0),
            TextBufferPoint(end_id, len(grapheme_clusters(end_text))),
            f"↑ {self._truncated_blocks} blocks truncated",
        )

    # -- worker plumbing -------------------------------------------------

    def _reclaim_submitted(self) -> None:
        self._worker_generation += 1
        self._worker_task_id = 0
        submitted, self._submitted_text = self._submitted_text, ""
        was_busy, self._worker_busy = self._worker_busy, False
        if was_busy and submitted:
            self._parser.feed(submitted)
            self._apply_blocks(self._parser.drain())

    def _replay_inline(self, text: str) -> None:
        if text:
            self._parser.feed(text)
            self._apply_blocks(self._parser.drain())

    def _drain_worker(self, *, force: bool = False) -> None:
        facility = self._worker_facility
        if (
            facility is None
            or (self._worker_busy and not force)
            or not self._pending_text
        ):
            return
        text = self._pending_text
        self._pending_text = ""
        if len(text.encode("utf-8")) > MAX_MARKDOWN_PENDING_BYTES:
            self._reclaim_submitted()
            self._parser.feed(text)
            self._apply_blocks(self._parser.drain())
            return
        payload = {"pending": self._parser.to_state(), "text": text}
        generation = self._worker_generation + 1
        self._worker_generation = generation
        self._worker_busy = True
        self._worker_task_id = 0
        self._submitted_text = text
        task_box: list[int] = [0]
        owner = weakref.ref(self)

        def completion_proxy(completion: WidgetWorkerCompletion) -> None:
            selected = owner()
            if selected is not None:
                selected._on_worker_completion(
                    completion, generation, task_box[0]
                )

        submission = facility.submit(
            _WORKER_FUNCTION_NAME,
            payload,
            completion_proxy,
            scope=self.widget_scope,
            group=f"markdown-view:{self.identifier}",
        )
        if not submission.accepted:
            self._reclaim_submitted()
            self._parser.feed(text)
            self._apply_blocks(self._parser.drain())
            self._diagnose(
                f"markdown-view.worker: parse job rejected "
                f"({submission.diagnostic})"
            )
            return
        self._worker_task_id = submission.task_id
        task_box[0] = submission.task_id

    def _on_worker_completion(
        self,
        completion: WidgetWorkerCompletion,
        generation: int,
        task_id: int,
    ) -> None:
        if (
            generation != self._worker_generation
            or task_id != self._worker_task_id
            or not self._worker_busy
        ):
            return
        self._worker_busy = False
        self._worker_task_id = 0
        submitted, self._submitted_text = self._submitted_text, ""
        if not completion.ok:
            self._diagnose(
                f"markdown-view.worker: parse job failed "
                f"({completion.error.value})"
            )
            self._replay_inline(submitted)
            self._drain_worker()
            return
        try:
            parser, blocks = _parse_worker_result(completion.result)
        except ValueError as error:
            self._diagnose(f"markdown-view.worker: {error}")
            self._replay_inline(submitted)
            self._drain_worker()
            return
        self._parser = parser
        self._apply_blocks(blocks)
        self._drain_worker()

    # -- lifecycle -------------------------------------------------------

    def on_mount(self) -> None:
        super().on_mount()
        owner = self.tree
        if owner is None:
            return
        facility = owner.widget_workers
        if facility is None:
            return
        if facility.registry.lookup(_WORKER_FUNCTION_NAME) is None:
            result = facility.registry.add(
                parse_markdown_append, "avui.widgets.markdown-view"
            )
            if not result.ok:
                self._diagnose(f"markdown-view.worker: {result.diagnostic}")
                return
        self._worker_facility = facility
        self._drain_worker()

    def on_unmount(self) -> None:
        self._reclaim_submitted()
        if self._pending_text:
            pending, self._pending_text = self._pending_text, ""
            self._parser.feed(pending)
            self._apply_blocks(self._parser.drain())
        self._worker_facility = None
        super().on_unmount()

    def _register_commands(self) -> None:
        super()._register_commands()
        commands = self._commands
        if commands is None:
            return
        definitions = (
            (
                "markdown.goto_anchor",
                "Scroll markdown to a heading anchor",
                (ArgField("slug", ArgKind.STRING, required=True),),
            ),
            (
                "markdown.activate_link",
                "Activate the markdown link nearest the viewport",
                (ArgField("ordinal", ArgKind.INTEGER),),
            ),
        )
        for command_id, title, schema in definitions:
            if not commands.is_registered(command_id):
                commands.register_command(command_id, title, schema)

        owner = weakref.ref(self)

        def add(
            command_id: str,
            handler: Callable[[MarkdownView, CommandContext], CommandResult],
            enabled: Callable[[MarkdownView, CommandContext], bool] | None = None,
        ) -> None:
            def guarded_enabled(context: CommandContext) -> bool:
                selected = owner()
                return selected is not None and (
                    enabled is None or enabled(selected, context)
                )

            def guarded_handler(context: CommandContext) -> CommandResult:
                selected = owner()
                if selected is None:
                    return CommandResult.failed("markdown view was destroyed")
                return handler(selected, context)

            self._command_handlers.append(
                commands.add_handler(
                    command_id,
                    HandlerTier.WIDGET_LOCAL,
                    self.identifier,
                    guarded_enabled if enabled is not None else None,
                    guarded_handler,
                )
            )

        def goto_handler(
            selected: MarkdownView, context: CommandContext
        ) -> CommandResult:
            slug = context.args.get("slug")
            if not isinstance(slug, str) or not slug:
                return CommandResult.failed(
                    _markdown_command_error(
                        "goto_anchor", "slug must be a non-empty string"
                    )
                )
            if not selected.goto_anchor(slug):
                return CommandResult.failed(
                    _markdown_command_error(
                        "goto_anchor", f"anchor {slug!r} is not available"
                    )
                )
            return CommandResult.completed()

        def activate_handler(
            selected: MarkdownView, context: CommandContext
        ) -> CommandResult:
            ordinal = context.args.get("ordinal")
            if ordinal is not None and (
                type(ordinal) is not int or isinstance(ordinal, bool)
            ):
                return CommandResult.failed(
                    _markdown_command_error(
                        "activate_link", "ordinal must be an integer"
                    )
                )
            if not selected.activate_link(ordinal):
                return CommandResult.failed(
                    _markdown_command_error(
                        "activate_link", "no live link is available"
                    )
                )
            return CommandResult.completed()

        add("markdown.goto_anchor", goto_handler)
        add("markdown.activate_link", activate_handler)

    def _register_input_handlers(self) -> None:
        super()._register_input_handlers()
        router = self._router
        if router is None:
            return
        owner = weakref.ref(self)

        def key_input(context: EventContext) -> None:
            selected = owner()
            if selected is None:
                return
            if _payload_string(context, "key") == "Enter":
                context.dispatch_command("markdown.activate_link", {})
                context.mark_handled()

        self._router_handlers.append(
            router.add_handler(self, "input.key.pressed", key_input)
        )

    # -- introspection ---------------------------------------------------

    @property
    def style_parts(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((*super().style_parts, *_MARKDOWN_STYLE_PARTS)))

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        output["markdown_view"] = {
            "max_blocks": self._max_blocks.get(),
            "toc": self._toc.get(),
            "anchors": self._anchors.get(),
            "highlight_theme": self._highlight_theme.get(),
            "block_count": len(self._blocks),
            "truncated_blocks": self._truncated_blocks,
            "toc_entries": [
                {
                    "ordinal": entry.ordinal,
                    "level": entry.level,
                    "title": entry.title,
                    "slug": entry.slug,
                }
                for entry in self.toc_entries
            ],
            "toc_truncated": self.toc_truncated,
            "links": [
                {
                    "ordinal": link.ordinal,
                    "label": link.label,
                    "url": link.url,
                    "line_id": link.line_id,
                }
                for link in self._links
            ],
            "pending_bytes": self._parser.pending_bytes,
            "pending_text_bytes": len(self._pending_text.encode("utf-8")),
            "markup_diagnostics": tuple(self._markup_diagnostics),
            "render_failures": self._render_failures,
            "worker_active": self._worker_busy,
        }
        return output


__all__ = [
    "DEFAULT_MARKDOWN_BLOCKS",
    "DEFAULT_MARKDOWN_BLOCK_BYTES",
    "MARKDOWN_HEAD_TRUNCATED_MARKER",
    "MARKDOWN_UNKNOWN_PREFIX",
    "MARKDOWN_UNHIGHLIGHTED_SUFFIX",
    "MAX_MARKDOWN_LINKS",
    "MAX_MARKDOWN_TOC_ENTRIES",
    "MarkdownBlock",
    "MarkdownBlockKind",
    "MarkdownBlockRegistry",
    "MarkdownLink",
    "MarkdownRegistryResult",
    "MarkdownTocEntry",
    "MarkdownView",
    "parse_markdown_append",
    "register_markdown_block",
    "register_markdown_highlight_adapter",
    "register_markdown_renderer",
]

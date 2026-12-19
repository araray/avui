"""Bounded opt-in inline markup grammar (AVUI-STY-009).

The grammar accepts ``[`` word-list ``]`` open tags, ``[/]`` innermost
closes, and the ``\\\\[``/``\\\\\\\\`` escapes. The vocabulary is exactly
the nine attribute words plus ``TokenTable`` token names — attribute
words take precedence over same-named tokens. A tag may additionally
carry ``link="<uri>"`` attributes (double-quoted, non-empty,
case-sensitive, and ``link=`` never directly follows an ASCII
identifier character, so ``blink="..."`` stays an attribute word);
the last one in a tag wins and later tags override enclosing ones.
URIs containing ``]`` or ``"`` cannot be expressed. Color literals, ``on``-colors, named close tags, and action words are
rejected with ``markup.unknown_word`` diagnostics and render literally.

Parsing is a pure function of (input, tokens). The input is sanitized
first (AVUI-TXT-002), so invisible control sequences never masquerade
as markup and every reported byte offset is well-defined: spans address
the result text's UTF-8 bytes; diagnostics carry byte offsets into the
sanitized input. Malformed markup never crashes — the offending
segment renders literally and a structured diagnostic is recorded.
Non-markup call sites never interpret bracket characters; only callers
of :func:`parse_markup` do.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import re

from avui.errors import ArgumentError
from avui.render import Attr, Hyperlink, Style
from avui.text import sanitize

from .tokens import Diagnostic, DiagnosticSeverity, TokenTable, valid_token_name

MAX_MARKUP_DEPTH = 16
MAX_MARKUP_DIAGNOSTICS = 64

_SOURCE = "avui.style.markup"

_ATTR_WORDS = {
    "bold": Attr.BOLD,
    "dim": Attr.DIM,
    "italic": Attr.ITALIC,
    "underline": Attr.UNDERLINE,
    "underline-double": Attr.UNDERLINE_DOUBLE,
    "reverse": Attr.REVERSE,
    "blink": Attr.BLINK,
    "strike": Attr.STRIKE,
    "conceal": Attr.CONCEAL,
}

_PREVIEW_CHARACTERS = 64


def _markup_argument(
    message: str,
    parameter: str,
    *,
    context: dict[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        source=_SOURCE,
        context=context,
    )


_ASCII_WHITESPACE = " \t\n\v\f\r"
_ASCII_WHITESPACE_RUN = re.compile(r"[ \t\n\v\f\r]+")

# link="<uri>" attribute: adjacent `link=`, double quotes, non-empty value.
# The ASCII identifier lookbehind keeps `blink="..."` (an attribute
# word, not a link) from matching and agrees byte-exactly with the C++
# hand-scan; single quotes and empty values never match and stay unknown
# words.
_LINK_ATTRIBUTE = re.compile(r'(?<![0-9A-Za-z_])link="([^"]+)"')


def _preview(value: str) -> str:
    # Unicode whitespace strip: Diagnostic.__post_init__ re-strips context the
    # same way, so the value recorded here is stable through validation.
    cleaned = sanitize(value).strip()
    if len(value) > _PREVIEW_CHARACTERS:
        cleaned = cleaned[:_PREVIEW_CHARACTERS] + "…"
    return cleaned or "<empty>"


def _split_words(value: str) -> list[str]:
    """Split on ASCII whitespace only, so both runtimes agree byte-exactly."""

    return [word for word in _ASCII_WHITESPACE_RUN.split(value) if word]


@dataclass(frozen=True, slots=True)
class MarkupSpan:
    """One closed tag's emphasis range, in result-text UTF-8 bytes."""

    start: int
    end: int
    style: Style

    def __post_init__(self) -> None:
        if type(self.start) is not int or type(self.end) is not int:
            raise _markup_argument(
                "markup span offsets must be integers",
                "start/end",
            )
        if not 0 <= self.start <= self.end:
            raise _markup_argument(
                "markup span offsets must satisfy 0 <= start <= end",
                "start/end",
            )
        if not isinstance(self.style, Style):
            raise _markup_argument(
                "markup span style must be a Style",
                "style",
            )


@dataclass(frozen=True, slots=True)
class MarkupResult:
    """Parsed markup output: sanitized text, byte-domain spans, diagnostics."""

    text: str
    spans: tuple[MarkupSpan, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()

    def __post_init__(self) -> None:
        if type(self.text) is not str:
            raise _markup_argument(
                "markup result text must be a string",
                "text",
            )
        spans: Any = self.spans
        if type(spans) is not tuple:
            if type(spans) is not list:
                raise _markup_argument(
                    "markup result spans must be a sequence",
                    "spans",
                )
            spans = tuple(spans)
        for span in spans:
            if not isinstance(span, MarkupSpan):
                raise _markup_argument(
                    "markup result spans must be MarkupSpan records",
                    "spans",
                )
        diagnostics: Any = self.diagnostics
        if type(diagnostics) is not tuple:
            if type(diagnostics) is not list:
                raise _markup_argument(
                    "markup result diagnostics must be a sequence",
                    "diagnostics",
                )
            diagnostics = tuple(diagnostics)
        for diagnostic in diagnostics:
            if not isinstance(diagnostic, Diagnostic):
                raise _markup_argument(
                    "markup result diagnostics must be Diagnostic records",
                    "diagnostics",
                )
        if len(diagnostics) > MAX_MARKUP_DIAGNOSTICS:
            raise _markup_argument(
                "markup result diagnostics exceed the retention bound",
                "diagnostics",
                context={"maximum_items": MAX_MARKUP_DIAGNOSTICS},
            )
        object.__setattr__(self, "spans", spans)
        object.__setattr__(self, "diagnostics", diagnostics)


class _OpenTag:
    __slots__ = ("output_start", "input_start", "style", "raw")

    def __init__(self, output_start: int, input_start: int, style: Style, raw: str) -> None:
        self.output_start = output_start
        self.input_start = input_start
        self.style = style
        self.raw = raw


def _resolve_words(
    words: list[str],
    tokens: TokenTable,
) -> tuple[Style, list[tuple[str, str]]]:
    """Fold the word list into one Style; report unknown words."""

    style = Style()
    unknown: list[tuple[str, str]] = []
    for word in words:
        attr = _ATTR_WORDS.get(word)
        if attr is not None:
            style = style.merge(Style(attrs=attr))
        elif tokens.contains(word):
            found = tokens.find(word)
            if found is not None:
                style = style.merge(found)
        elif valid_token_name(word) and "." in word:
            unknown.append(("markup.unknown_token", word))
        else:
            unknown.append(("markup.unknown_word", word))
    return style, unknown


def parse_markup(text: str, tokens: TokenTable) -> MarkupResult:
    """Parse bounded inline markup into sanitized text and byte-domain spans."""

    if type(text) is not str:
        raise _markup_argument(
            "markup input must be a string",
            "text",
        )
    if not isinstance(tokens, TokenTable):
        raise _markup_argument(
            "markup tokens must be a TokenTable",
            "tokens",
        )

    data = sanitize(text)
    pieces: list[str] = []
    output_bytes = 0
    input_bytes = 0
    stack: list[_OpenTag] = []
    spans: list[MarkupSpan] = []
    diagnostics: list[Diagnostic] = []

    def emit(piece: str) -> None:
        nonlocal output_bytes
        if piece:
            pieces.append(piece)
            output_bytes += len(piece.encode("utf-8"))

    def record(
        code: str,
        context: str,
        message: str,
        hint: str,
    ) -> None:
        if len(diagnostics) >= MAX_MARKUP_DIAGNOSTICS:
            return
        diagnostics.append(
            Diagnostic(DiagnosticSeverity.ERROR, code, context, message, hint)
        )

    length = len(data)
    index = 0
    literal_start = 0

    while index < length:
        character = data[index]
        if character == "\\" and index + 1 < length and data[index + 1] in ("[", "\\"):
            emit(data[literal_start:index])
            emit(data[index + 1])
            input_bytes += len(data[index : index + 2].encode("utf-8"))
            index += 2
            literal_start = index
        elif character == "[" and data.startswith("[/]", index):
            emit(data[literal_start:index])
            input_bytes += 3
            index += 3
            literal_start = index
            if stack:
                entry = stack.pop()
                spans.append(
                    MarkupSpan(entry.output_start, output_bytes, entry.style)
                )
            else:
                record(
                    "markup.unterminated_tag",
                    "[/]",
                    f"markup close at byte {input_bytes - 3} has no open tag",
                    "open a tag before closing one",
                )
                emit("[/]")
        elif character == "[":
            open_index = index
            close = data.find("]", open_index + 1)
            if close < 0:
                emit(data[literal_start:length])
                record(
                    "markup.unterminated_tag",
                    _preview(data[open_index:length]),
                    f"markup tag opened at byte {input_bytes} has no closing bracket",
                    "close the tag or escape the bracket with a backslash",
                )
                input_bytes += len(data[open_index:].encode("utf-8"))
                index = length
                literal_start = length
                break
            segment = data[open_index : close + 1]
            segment_bytes = len(segment.encode("utf-8"))
            segment_start = input_bytes
            emit(data[literal_start:open_index])
            literal_start = close + 1
            input_bytes += segment_bytes
            index = close + 1
            inner = data[open_index + 1 : close]
            links = _LINK_ATTRIBUTE.findall(inner)
            words = _split_words(_LINK_ATTRIBUTE.sub(" ", inner))
            if not words and not links:
                record(
                    "markup.unknown_word",
                    _preview(segment),
                    f"markup tag at byte {segment_start} has no words",
                    "use an attribute word or a semantic token name",
                )
                emit(segment)
                continue
            style, unknown = _resolve_words(words, tokens)
            if unknown:
                for code, word in unknown:
                    record(
                        code,
                        _preview(word),
                        f"unknown markup word '{word}' in tag at byte {segment_start}",
                        "use an attribute word or a semantic token name"
                        if code == "markup.unknown_word"
                        else "define the token or use an attribute word",
                    )
                emit(segment)
                continue
            if len(stack) >= MAX_MARKUP_DEPTH:
                record(
                    "markup.depth_overflow",
                    _preview(segment),
                    f"markup nesting at byte {segment_start} exceeds the maximum depth {MAX_MARKUP_DEPTH}",
                    "close an open tag before opening another",
                )
                emit(segment)
                continue
            for uri in links:
                style = style.merge(Style(link=Hyperlink(uri)))
            cumulative = Style()
            for enclosing in stack:
                cumulative = cumulative.merge(enclosing.style)
            stack.append(
                _OpenTag(
                    output_bytes,
                    segment_start,
                    cumulative.merge(style),
                    segment,
                )
            )
        else:
            index += 1

    emit(data[literal_start:length])
    for entry in stack:
        record(
            "markup.unterminated_tag",
            _preview(entry.raw),
            f"markup tag opened at byte {entry.input_start} was never closed",
            "add a [/] close tag",
        )
    return MarkupResult("".join(pieces), tuple(spans), tuple(diagnostics))

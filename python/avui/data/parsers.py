"""Total, streaming data parsers and untrusted-byte preprocessing.

This module implements all eleven parsers from file 06, Table 7.12 plus the
fixed decode -> escape stripping -> tab expansion pipeline (AVUI-DAT-021..023).
Malformed input is represented by counters, error records, or a run-level
diagnostic; data errors never escape and terminate a provider callback.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import codecs
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
import json
from types import MappingProxyType
from typing import cast

from avui.errors import ArgumentError, ValidationError
from avui.text import REPLACEMENT_CHAR, code_point_width

from .models import JsonObject, JsonValue
from .regex_lite import BudgetRegex, RegexCompileError
from .sample import SampleError, _copy_exact_json


PARSER_KINDS = frozenset(
    {
        "raw",
        "lines",
        "columns",
        "csv",
        "tsv",
        "json",
        "jsonl",
        "regex",
        "kv",
        "proc",
        "passthrough",
    }
)
STRUCTURED_PARSER_KINDS = PARSER_KINDS - {"raw", "lines"}
DEFAULT_MAX_PARSE_BYTES = 8 * 1024 * 1024
MAX_PARSE_BYTES = 2**31 - 1
MAX_TAB_WIDTH = 255
_MAX_I64 = 2**63 - 1


class ParserError(ValidationError):
    """An invalid parser declaration or parser lifecycle operation."""


@dataclass(frozen=True, slots=True)
class ParserSpec:
    kind: str = "raw"
    options: Mapping[str, object] = field(default_factory=dict)
    keep_raw: bool | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, str) or not self.kind:
            raise ParserError("parser kind must be a non-empty string")
        if not isinstance(self.options, Mapping):
            raise ParserError("parser options must be an object")
        normalized: dict[str, object] = {}
        for key, value in self.options.items():
            if not isinstance(key, str):
                raise ParserError("parser option names must be strings")
            normalized[key] = deepcopy(value)
        if self.keep_raw is not None and type(self.keep_raw) is not bool:
            raise ParserError("parser keep_raw must be a boolean or None")
        object.__setattr__(self, "options", MappingProxyType(normalized))


@dataclass(frozen=True, slots=True)
class ParseOutcome:
    records: tuple[JsonObject, ...] = ()
    skipped: int = 0
    malformed: int = 0
    short_rows: int = 0
    run_error: bool = False
    error: str = ""

    def __post_init__(self) -> None:
        for name in ("skipped", "malformed", "short_rows"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ArgumentError(
                    f"parse outcome {name} must be non-negative",
                    parameter=name,
                    source="avui.data.ParseOutcome",
                )
        if type(self.run_error) is not bool:
            raise ArgumentError(
                "parse outcome run_error must be a boolean",
                parameter="run_error",
                source="avui.data.ParseOutcome",
            )
        if not isinstance(self.error, str):
            raise ArgumentError(
                "parse outcome error must be a string",
                parameter="error",
                source="avui.data.ParseOutcome",
            )


def is_parser_kind(kind: object) -> bool:
    return isinstance(kind, str) and kind in PARSER_KINDS


def default_keep_raw(kind: str) -> bool:
    if not is_parser_kind(kind):
        raise ParserError(f"unknown parser kind {kind!r}")
    return kind not in STRUCTURED_PARSER_KINDS


def make_error_record(message: str, raw: str) -> JsonObject:
    return {"_error": message, "_raw": raw}


def _safe_raw(value: object) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError, RecursionError):
        try:
            return repr(value)
        except BaseException:
            return f"<{type(value).__name__}>"


class _SanitizeState:
    NORMAL = 0
    ESCAPE = 1
    CSI = 2
    OSC = 3
    OSC_ESCAPE = 4
    STRING = 5
    STRING_ESCAPE = 6
    ESCAPE_INTERMEDIATE = 7


class IncrementalParserSanitizer:
    """Stateful escape stripping and display-cell tab expansion.

    Escape state spans chunks, so an attacker cannot expose an OSC payload by
    placing ``ESC ]`` and its terminator in different reads.  No escape payload
    is retained, keeping an unterminated control string O(1) in memory.
    """

    __slots__ = ("_column", "_finished", "_preserve_tabs", "_state", "_tab_width")

    def __init__(self, *, tab_width: int = 8, preserve_tabs: bool = False) -> None:
        if type(tab_width) is not int or not 0 <= tab_width <= MAX_TAB_WIDTH:
            raise ParserError(f"tab_width must be in range 0..{MAX_TAB_WIDTH}")
        if type(preserve_tabs) is not bool:
            raise ParserError("preserve_tabs must be a boolean")
        self._tab_width = tab_width or 1
        self._preserve_tabs = preserve_tabs
        self._column = 0
        self._state = _SanitizeState.NORMAL
        self._finished = False

    def feed(self, text: str) -> str:
        if self._finished:
            raise ParserError("cannot feed a finished parser sanitizer")
        if not isinstance(text, str):
            raise ArgumentError(
                "parser sanitizer input must be text",
                parameter="text",
                source="avui.data.IncrementalParserSanitizer.feed",
            )
        output: list[str] = []
        position = 0
        while position < len(text):
            character = text[position]
            codepoint = ord(character)
            state = self._state
            consume = True
            if state == _SanitizeState.NORMAL:
                if codepoint == 0x1B:
                    self._state = _SanitizeState.ESCAPE
                elif character == "\t" and self._preserve_tabs:
                    output.append(character)
                    self._column += 1
                elif character == "\t":
                    spaces = self._tab_width - self._column % self._tab_width
                    output.append(" " * spaces)
                    self._column += spaces
                elif character == "\n":
                    output.append(character)
                    self._column = 0
                elif character == "\r" and position + 1 < len(text) and text[
                    position + 1
                ] == "\n":
                    # CRLF is the RFC 4180 record separator: one newline,
                    # never a control-rendered pair (see text.sanitize).
                    output.append("\n")
                    position += 1
                    self._column = 0
                elif (
                    codepoint < 0x20
                    or codepoint == 0x7F
                    or 0x80 <= codepoint <= 0x9F
                    or 0xD800 <= codepoint <= 0xDFFF
                ):
                    output.append(REPLACEMENT_CHAR)
                    self._column += 1
                else:
                    output.append(character)
                    self._column += code_point_width(codepoint)
            elif state == _SanitizeState.ESCAPE:
                if character == "[":
                    self._state = _SanitizeState.CSI
                elif character == "]":
                    self._state = _SanitizeState.OSC
                elif character in {"P", "X", "^", "_"}:
                    self._state = _SanitizeState.STRING
                elif 0x20 <= codepoint <= 0x2F:
                    self._state = _SanitizeState.ESCAPE_INTERMEDIATE
                elif 0x30 <= codepoint <= 0x7E:
                    self._state = _SanitizeState.NORMAL
                else:
                    self._state = _SanitizeState.NORMAL
                    consume = False
            elif state == _SanitizeState.CSI:
                if 0x40 <= codepoint <= 0x7E:
                    self._state = _SanitizeState.NORMAL
            elif state == _SanitizeState.OSC:
                if codepoint == 0x07:
                    self._state = _SanitizeState.NORMAL
                elif codepoint == 0x1B:
                    self._state = _SanitizeState.OSC_ESCAPE
            elif state == _SanitizeState.OSC_ESCAPE:
                if character == "\\":
                    self._state = _SanitizeState.NORMAL
                elif codepoint != 0x1B:
                    self._state = _SanitizeState.OSC
            elif state == _SanitizeState.STRING:
                if codepoint == 0x1B:
                    self._state = _SanitizeState.STRING_ESCAPE
            elif state == _SanitizeState.STRING_ESCAPE:
                if character == "\\":
                    self._state = _SanitizeState.NORMAL
                elif codepoint != 0x1B:
                    self._state = _SanitizeState.STRING
            elif state == _SanitizeState.ESCAPE_INTERMEDIATE:
                if 0x30 <= codepoint <= 0x7E:
                    self._state = _SanitizeState.NORMAL
            else:
                raise AssertionError(f"unknown parser sanitizer state: {state}")
            if consume:
                position += 1
        return "".join(output)

    def finish(self) -> str:
        if self._finished:
            return ""
        self._finished = True
        self._state = _SanitizeState.NORMAL
        return ""


def _decoder(encoding: str, errors: str) -> codecs.IncrementalDecoder:
    if not isinstance(encoding, str) or not encoding:
        raise ParserError("parser encoding must be a non-empty string")
    if errors not in {"strict", "replace", "ignore"}:
        raise ParserError("parser errors must be strict, replace, or ignore")
    try:
        factory = codecs.getincrementaldecoder(encoding)
    except LookupError as error:
        raise ParserError(f"unknown parser encoding {encoding!r}") from error
    return factory(errors=errors)


def sanitize_for_parsing(
    value: str | bytes,
    *,
    encoding: str = "utf-8",
    errors: str = "replace",
    tab_width: int = 8,
) -> str:
    """Run the complete preprocessing pipeline for a finite byte string."""

    sanitizer = IncrementalParserSanitizer(tab_width=tab_width)
    if isinstance(value, bytes):
        decoder = _decoder(encoding, errors)
        text = decoder.decode(value, final=True)
    elif isinstance(value, str):
        text = value
    else:
        raise ArgumentError(
            "parser input must be text or bytes",
            parameter="value",
            source="avui.data.sanitize_for_parsing",
        )
    return sanitizer.feed(text) + sanitizer.finish()


def _option(options: Mapping[str, object], key: str) -> object | None:
    return options.get(key)


def _bool_option(
    options: Mapping[str, object], key: str, fallback: bool, kind: str
) -> bool:
    value = _option(options, key)
    if value is None:
        return fallback
    if type(value) is not bool:
        raise ParserError(f"{kind}: option {key!r} must be a boolean")
    return value


def _string_option(
    options: Mapping[str, object], key: str, fallback: str, kind: str
) -> str:
    value = _option(options, key)
    if value is None:
        return fallback
    if not isinstance(value, str):
        raise ParserError(f"{kind}: option {key!r} must be a string")
    return value


def _integer_option(
    options: Mapping[str, object], key: str, fallback: int, kind: str
) -> int:
    value = _option(options, key)
    if value is None:
        return fallback
    if type(value) is not int:
        raise ParserError(f"{kind}: option {key!r} must be an integer")
    return value


def _names_option(
    options: Mapping[str, object], key: str, kind: str
) -> tuple[str, ...]:
    value = _option(options, key)
    if value is None:
        return ()
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ParserError(f"{kind}: option {key!r} must be an array of strings")
    names = tuple(value)
    if not all(isinstance(name, str) and name for name in names):
        raise ParserError(
            f"{kind}: option {key!r} must be an array of non-empty strings"
        )
    if len(set(names)) != len(names):
        raise ParserError(f"{kind}: option {key!r} contains duplicate names")
    return cast(tuple[str, ...], names)


def _header_option(
    options: Mapping[str, object], kind: str
) -> tuple[bool, tuple[str, ...]]:
    value = _option(options, "header")
    if value is None:
        return False, ()
    if type(value) is bool:
        return value, ()
    copied = dict(options)
    copied["header"] = value
    return False, _names_option(copied, "header", kind)


class RecordParser(ABC):
    """One streaming parser context for one run or batch."""

    __slots__ = (
        "_error",
        "_finished",
        "_keep_raw",
        "_kind",
        "_malformed",
        "_pending",
        "_records",
        "_run_error",
        "_short_rows",
        "_skipped",
    )

    def __init__(self, kind: str, keep_raw: bool) -> None:
        self._kind = kind
        self._keep_raw = keep_raw
        self._records: list[JsonObject] = []
        self._pending = ""
        self._skipped = 0
        self._malformed = 0
        self._short_rows = 0
        self._run_error = False
        self._error = ""
        self._finished = False

    @classmethod
    def create(cls, spec: ParserSpec) -> RecordParser:
        if not isinstance(spec, ParserSpec):
            raise ParserError("parser declaration must be a ParserSpec")
        if not is_parser_kind(spec.kind):
            raise ParserError(f"unknown parser kind {spec.kind!r}")
        keep_raw = (
            default_keep_raw(spec.kind) if spec.keep_raw is None else spec.keep_raw
        )
        options = spec.options
        factories: dict[str, Callable[[bool, Mapping[str, object]], RecordParser]] = {
            "raw": _RawParser,
            "lines": _LinesParser,
            "columns": _ColumnsParser,
            "csv": _CsvParser,
            "tsv": _TsvParser,
            "json": _JsonParser,
            "jsonl": _JsonlParser,
            "regex": _RegexParser,
            "kv": _KvParser,
            "proc": _ProcParser,
            "passthrough": _PassthroughParser,
        }
        return factories[spec.kind](keep_raw, options)

    @property
    def kind(self) -> str:
        return self._kind

    @property
    def keep_raw(self) -> bool:
        return self._keep_raw

    @property
    def skipped(self) -> int:
        return self._skipped

    @property
    def malformed(self) -> int:
        return self._malformed

    @property
    def short_rows(self) -> int:
        return self._short_rows

    @property
    def run_error(self) -> bool:
        return self._run_error

    @property
    def error(self) -> str:
        return self._error

    @property
    def can_checkpoint_stream_progress(self) -> bool:
        """Whether no incomplete logical record is retained by the parser."""

        return not self._pending

    def feed(self, text: str) -> None:
        if self._finished:
            raise ParserError(f"cannot feed finished {self.kind} parser")
        if not isinstance(text, str):
            raise ArgumentError(
                "record parser feed requires sanitized text",
                parameter="text",
                source="avui.data.RecordParser.feed",
            )
        if self._run_error:
            return
        self._pending += text
        start = 0
        while True:
            newline = self._pending.find("\n", start)
            if newline < 0:
                break
            end = newline
            if end > start and self._pending[end - 1] == "\r":
                end -= 1
            self._process_line(self._pending[start:end])
            start = newline + 1
            if self._run_error:
                self._pending = ""
                return
        self._pending = self._pending[start:]

    def feed_record(self, record: object) -> None:
        self._require_active()
        self._emit_error("structured record fed to a text parser", _safe_raw(record))

    def take_records(self) -> tuple[JsonObject, ...]:
        records = tuple(self._records)
        self._records.clear()
        return records

    def finish(self) -> ParseOutcome:
        self._require_active()
        self._finished = True
        if not self._run_error:
            pending = self._pending
            self._pending = ""
            self._process_tail(pending)
        self._pending = ""
        return ParseOutcome(
            self.take_records(),
            self._skipped,
            self._malformed,
            self._short_rows,
            self._run_error,
            self._error,
        )

    def _require_active(self) -> None:
        if self._finished:
            raise ParserError(f"cannot operate on finished {self.kind} parser")

    @abstractmethod
    def _process_line(self, line: str) -> None:
        raise AssertionError("abstract record-parser line hook invoked")

    def _process_tail(self, tail: str) -> None:
        if tail:
            self._process_line(tail)

    def _set_run_error(self, message: str, *, malformed: bool = False) -> None:
        if malformed:
            self._malformed += 1
        self._run_error = True
        self._error = message

    def _emit(self, record: JsonObject) -> None:
        self._records.append(record)

    def _emit_error(self, message: str, raw: str) -> None:
        self._malformed += 1
        self._emit(make_error_record(message, raw))

    def _with_raw(self, record: JsonObject, raw: str) -> JsonObject:
        if self._keep_raw:
            record["_raw"] = raw
        return record


class ParserPipeline:
    """Incremental untrusted bytes feeding one total record parser."""

    __slots__ = (
        "_bytes",
        "_decoder",
        "_finished",
        "_max_bytes",
        "_parser",
        "_sanitizer",
    )

    def __init__(
        self,
        spec: ParserSpec,
        *,
        encoding: str = "utf-8",
        errors: str = "replace",
        tab_width: int = 8,
        max_bytes: int = DEFAULT_MAX_PARSE_BYTES,
    ) -> None:
        if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_PARSE_BYTES:
            raise ParserError(f"parser max_bytes must be in range 1..{MAX_PARSE_BYTES}")
        self._parser = RecordParser.create(spec)
        self._decoder = _decoder(encoding, errors)
        # Tabs used as declared lexical separators must survive long enough to
        # realize the parser. Tabs in record content are expanded here as
        # required; raw/lines and the default whitespace parser never preserve
        # them. TSV is the common special case, while code declarations may
        # select a tab literal for columns/CSV/KV as well.
        lexical_tab = spec.kind == "tsv" or (
            spec.kind == "csv" and spec.options.get("delimiter") == "\t"
        )
        lexical_tab = lexical_tab or (
            spec.kind == "columns" and spec.options.get("sep") == "\t"
        )
        lexical_tab = lexical_tab or (
            spec.kind == "kv"
            and (
                spec.options.get("sep") == "\t" or spec.options.get("pair_sep") == "\t"
            )
        )
        self._sanitizer = IncrementalParserSanitizer(
            tab_width=tab_width, preserve_tabs=lexical_tab
        )
        self._max_bytes = max_bytes
        self._bytes = 0
        self._finished = False

    @property
    def parser(self) -> RecordParser:
        return self._parser

    def feed_bytes(self, chunk: bytes) -> None:
        if self._finished:
            raise ParserError("cannot feed a finished parser pipeline")
        if not isinstance(chunk, bytes):
            raise ArgumentError(
                "parser pipeline chunks must be bytes",
                parameter="chunk",
                source="avui.data.ParserPipeline.feed_bytes",
            )
        if self._parser.run_error:
            return
        self._bytes += len(chunk)
        if self._bytes > self._max_bytes:
            self._parser._set_run_error(  # noqa: SLF001 - owning facade
                f"parser input exceeded {self._max_bytes} bytes", malformed=True
            )
            return
        try:
            decoded = self._decoder.decode(chunk, final=False)
        except UnicodeDecodeError:
            self._parser._set_run_error(  # noqa: SLF001 - owning facade
                "parser input could not be decoded under strict policy",
                malformed=True,
            )
            return
        self._parser.feed(self._sanitizer.feed(decoded))

    def feed_record(self, record: object) -> None:
        if self._finished:
            raise ParserError("cannot feed a finished parser pipeline")
        self._parser.feed_record(record)

    def take_records(self) -> tuple[JsonObject, ...]:
        return self._parser.take_records()

    def checkpoint_stream_progress(self) -> bool:
        """Re-arm the input bound after a streaming parser made progress.

        Long-lived sources cannot count their lifetime byte total against a
        per-record/parser-work bound: an ordinary log would otherwise fail
        permanently after the first ``max_bytes`` of well-formed records.
        Callers invoke this only after records or counted skips/malformed rows
        were drained.  Any unterminated tail remains owned by the parser and is
        still bounded by the next checkpoint window plus one input chunk.
        Whole-document parsers make no progress until completion and therefore
        never re-arm this bound early.
        """

        if self._finished:
            raise ParserError("cannot checkpoint a finished parser pipeline")
        if self._parser.run_error:
            raise ParserError("cannot checkpoint a failed parser pipeline")
        if not self._parser.can_checkpoint_stream_progress:
            return False
        self._bytes = 0
        return True

    def finish(self) -> ParseOutcome:
        if self._finished:
            raise ParserError("cannot finish a parser pipeline twice")
        self._finished = True
        if not self._parser.run_error:
            try:
                decoded = self._decoder.decode(b"", final=True)
            except UnicodeDecodeError:
                self._parser._set_run_error(  # noqa: SLF001 - owning facade
                    "parser input ended with an incomplete encoded sequence",
                    malformed=True,
                )
            else:
                self._parser.feed(self._sanitizer.feed(decoded))
                self._parser.feed(self._sanitizer.finish())
        return self._parser.finish()


def parse_bytes(
    value: bytes,
    spec: ParserSpec,
    *,
    encoding: str = "utf-8",
    errors: str = "replace",
    tab_width: int = 8,
    max_bytes: int = DEFAULT_MAX_PARSE_BYTES,
) -> ParseOutcome:
    pipeline = ParserPipeline(
        spec,
        encoding=encoding,
        errors=errors,
        tab_width=tab_width,
        max_bytes=max_bytes,
    )
    pipeline.feed_bytes(value)
    return pipeline.finish()


class _RawParser(RecordParser):
    def __init__(self, keep_raw: bool, options: Mapping[str, object]) -> None:
        del options
        super().__init__("raw", keep_raw)

    def _process_line(self, line: str) -> None:
        self._emit({"line": line})


class _LinesParser(RecordParser):
    __slots__ = ("_skip_empty", "_skip_pattern", "_strip")

    def __init__(self, keep_raw: bool, options: Mapping[str, object]) -> None:
        super().__init__("lines", keep_raw)
        self._strip = _bool_option(options, "strip", False, self.kind)
        self._skip_empty = _bool_option(options, "skip_empty", False, self.kind)
        pattern = _string_option(options, "skip_pattern", "", self.kind)
        try:
            self._skip_pattern = BudgetRegex(pattern) if pattern else None
        except RegexCompileError as error:
            raise ParserError(
                f"lines: skip_pattern does not compile: {error.message}"
            ) from error

    def _process_line(self, line: str) -> None:
        value = line.strip() if self._strip else line
        if self._skip_empty and not value:
            self._skipped += 1
            return
        if self._skip_pattern is not None:
            match = self._skip_pattern.search(value)
            if match.budget_exceeded:
                self._set_run_error("lines: skip_pattern too slow")
                return
            if match.matched:
                self._skipped += 1
                return
        self._emit({"line": value})


def _split_fields(value: str, separator: str | None, maxsplit: int) -> list[str]:
    if separator is None:
        return value.split(None, maxsplit) if maxsplit >= 0 else value.split()
    return value.split(separator, maxsplit) if maxsplit >= 0 else value.split(separator)


class _ColumnsParser(RecordParser):
    __slots__ = (
        "_header",
        "_header_consumed",
        "_maxsplit",
        "_names",
        "_separator",
        "_short_policy",
        "_skip_rows",
        "_skipped_rows",
    )

    def __init__(self, keep_raw: bool, options: Mapping[str, object]) -> None:
        super().__init__("columns", keep_raw)
        separator = _string_option(options, "sep", "whitespace", self.kind)
        if separator == "whitespace":
            self._separator: str | None = None
        elif not separator:
            raise ParserError("columns: sep must be 'whitespace' or non-empty")
        else:
            self._separator = separator
        self._header, header_names = _header_option(options, self.kind)
        names = _names_option(options, "names", self.kind)
        if names and header_names:
            raise ParserError("columns: names and array-valued header conflict")
        self._names = list(names or header_names)
        self._skip_rows = _integer_option(options, "skip_rows", 0, self.kind)
        if self._skip_rows < 0:
            raise ParserError("columns: skip_rows must be non-negative")
        explicit_maxsplit = _option(options, "maxsplit") is not None
        self._maxsplit = _integer_option(options, "maxsplit", -1, self.kind)
        if explicit_maxsplit and self._maxsplit < 0:
            raise ParserError("columns: maxsplit must be non-negative")
        if not explicit_maxsplit and self._names:
            self._maxsplit = len(self._names) - 1
        self._short_policy = _string_option(options, "short_rows", "pad", self.kind)
        if self._short_policy not in {"pad", "skip"}:
            raise ParserError("columns: short_rows must be 'pad' or 'skip'")
        self._skipped_rows = 0
        self._header_consumed = bool(header_names)

    def _process_line(self, line: str) -> None:
        if self._skipped_rows < self._skip_rows:
            self._skipped_rows += 1
            self._skipped += 1
            return
        if self._header and not self._names and not self._header_consumed:
            self._header_consumed = True
            self._names = _split_fields(line, self._separator, self._maxsplit)
            if not self._names or len(set(self._names)) != len(self._names):
                self._emit_error("columns: invalid or duplicate header names", line)
            return
        self._header_consumed = True
        fields = _split_fields(line, self._separator, self._maxsplit)
        if not fields:
            return
        record: JsonObject = {}
        if self._names:
            if len(fields) < len(self._names):
                self._short_rows += 1
                if self._short_policy == "skip":
                    self._skipped += 1
                    return
            for index, name in enumerate(self._names):
                record[name] = fields[index] if index < len(fields) else None
        else:
            record = {f"c{index}": field for index, field in enumerate(fields)}
        self._emit(self._with_raw(record, line))


class _DelimitedParser(RecordParser):
    __slots__ = (
        "_after_quote",
        "_current",
        "_delimiter",
        "_field_start",
        "_fields",
        "_header",
        "_header_consumed",
        "_in_quote",
        "_names",
        "_quote",
        "_raw_lines",
    )

    def __init__(
        self,
        kind: str,
        keep_raw: bool,
        options: Mapping[str, object],
        delimiter: str,
    ) -> None:
        super().__init__(kind, keep_raw)
        selected = (
            delimiter
            if kind == "tsv"
            else _string_option(options, "delimiter", delimiter, kind)
        )
        if len(selected) != 1:
            raise ParserError(f"{kind}: delimiter must be one character")
        quote = _string_option(options, "quotechar", '"', kind)
        if len(quote) != 1 or selected == quote:
            raise ParserError(
                f"{kind}: quotechar must be one character distinct from delimiter"
            )
        dialect = _string_option(options, "dialect", "excel", kind)
        if dialect != "excel":
            raise ParserError(
                f"{kind}: unsupported dialect {dialect!r} (RFC 4180 excel only)"
            )
        self._delimiter = selected
        self._quote = quote
        self._header, header_names = _header_option(options, kind)
        names = _names_option(options, "names", kind)
        if names and header_names:
            raise ParserError(f"{kind}: names and array-valued header conflict")
        self._names = list(names or header_names)
        self._header_consumed = bool(header_names)
        self._fields: list[str] = []
        self._current: list[str] = []
        self._in_quote = False
        self._after_quote = False
        self._field_start = True
        self._raw_lines: list[str] = []

    def _reset_record(self) -> None:
        self._fields.clear()
        self._current.clear()
        self._in_quote = False
        self._after_quote = False
        self._field_start = True
        self._raw_lines.clear()

    @property
    def can_checkpoint_stream_progress(self) -> bool:
        return super().can_checkpoint_stream_progress and not self._raw_lines

    def _process_line(self, line: str) -> None:
        if self._raw_lines:
            self._current.append("\n")
        self._raw_lines.append(line)
        position = 0
        while position < len(line):
            character = line[position]
            if self._in_quote:
                if character == self._quote:
                    if position + 1 < len(line) and line[position + 1] == self._quote:
                        self._current.append(self._quote)
                        position += 1
                    else:
                        self._in_quote = False
                        self._after_quote = True
                else:
                    self._current.append(character)
            elif self._after_quote:
                if character == self._delimiter:
                    self._fields.append("".join(self._current))
                    self._current.clear()
                    self._after_quote = False
                    self._field_start = True
                else:
                    raw = "\n".join(self._raw_lines)
                    self._reset_record()
                    self._emit_error(
                        f"{self.kind}: unexpected character after closing quote", raw
                    )
                    return
            elif character == self._quote:
                if not self._field_start:
                    raw = "\n".join(self._raw_lines)
                    self._reset_record()
                    self._emit_error(f"{self.kind}: quote inside unquoted field", raw)
                    return
                self._in_quote = True
                self._field_start = False
            elif character == self._delimiter:
                self._fields.append("".join(self._current))
                self._current.clear()
                self._field_start = True
            else:
                self._current.append(character)
                self._field_start = False
            position += 1
        if not self._in_quote:
            self._complete_record()

    def _complete_record(self) -> None:
        self._fields.append("".join(self._current))
        fields = self._fields.copy()
        raw = "\n".join(self._raw_lines)
        self._reset_record()
        if self._header and not self._names and not self._header_consumed:
            self._header_consumed = True
            if (
                not fields
                or any(not name for name in fields)
                or len(set(fields)) != len(fields)
            ):
                self._emit_error(f"{self.kind}: invalid or duplicate header names", raw)
            else:
                self._names = fields
            return
        self._header_consumed = True
        if self._names and len(fields) != len(self._names):
            self._emit_error(
                f"{self.kind}: column-count mismatch (got {len(fields)}, "
                f"expected {len(self._names)})",
                raw,
            )
            return
        record: JsonObject
        if self._names:
            record = dict(zip(self._names, fields))
        else:
            record = {f"c{index}": value for index, value in enumerate(fields)}
        self._emit(self._with_raw(record, raw))

    def _process_tail(self, tail: str) -> None:
        if tail:
            self._process_line(tail)
        if self._in_quote:
            raw = "\n".join(self._raw_lines)
            self._reset_record()
            self._emit_error(f"{self.kind}: unterminated quoted field", raw)


class _CsvParser(_DelimitedParser):
    def __init__(self, keep_raw: bool, options: Mapping[str, object]) -> None:
        super().__init__("csv", keep_raw, options, ",")


class _TsvParser(_DelimitedParser):
    def __init__(self, keep_raw: bool, options: Mapping[str, object]) -> None:
        super().__init__("tsv", keep_raw, options, "\t")


def _json_constant(value: str) -> None:
    # json.loads' parse_constant hook rejects by raising; the ValueError
    # domain is preserved because ParserError subclasses ValueError and both
    # call sites catch it to convert malformed input into run diagnostics.
    raise ParserError(f"non-finite JSON constant {value}")


def _load_exact_json(raw: str) -> JsonValue:
    value = json.loads(raw, parse_constant=_json_constant)
    return cast(JsonValue, _copy_exact_json(value, "$"))


def _json_pointer_segment(segment: str) -> str:
    output: list[str] = []
    position = 0
    while position < len(segment):
        if segment[position] != "~":
            output.append(segment[position])
            position += 1
            continue
        if position + 1 >= len(segment) or segment[position + 1] not in {"0", "1"}:
            raise KeyError(segment)
        output.append("~" if segment[position + 1] == "0" else "/")
        position += 2
    return "".join(output)


def _navigate_json(value: JsonValue, path: str) -> JsonValue:
    current = value
    segments = (
        [_json_pointer_segment(segment) for segment in path[1:].split("/")]
        if path.startswith("/")
        else path.split(".")
    )
    for segment in segments:
        if isinstance(current, dict):
            if segment not in current:
                raise KeyError(segment)
            current = current[segment]
        elif isinstance(current, list):
            if not segment.isascii() or not segment.isdecimal():
                raise KeyError(segment)
            index = int(segment)
            if index >= len(current):
                raise KeyError(segment)
            current = current[index]
        else:
            raise KeyError(segment)
    return current


class _JsonParser(RecordParser):
    __slots__ = ("_array", "_document", "_path")

    def __init__(self, keep_raw: bool, options: Mapping[str, object]) -> None:
        super().__init__("json", keep_raw)
        self._path = _string_option(options, "path", "", self.kind)
        self._array = _bool_option(options, "array", False, self.kind)
        self._document: list[str] = []

    @property
    def can_checkpoint_stream_progress(self) -> bool:
        # A whole-document parser cannot release any input before finish().
        return False

    def _process_line(self, line: str) -> None:
        self._document.append(line + "\n")

    def _process_tail(self, tail: str) -> None:
        self._document.append(tail)
        raw = "".join(self._document)
        try:
            value = _load_exact_json(raw)
        except (json.JSONDecodeError, SampleError, ValueError, RecursionError):
            self._set_run_error("json: undecodable document", malformed=True)
            return
        if self._path:
            try:
                value = _navigate_json(value, self._path)
            except (KeyError, ValueError):
                self._set_run_error(f"json: path {self._path!r} not found")
                return
        # C++ parity: selected arrays are record sequences. ``array`` also
        # documents and validates the caller's expectation at declaration.
        if self._array and not isinstance(value, list):
            self._set_run_error("json: array was requested but value is not an array")
            return
        values = value if isinstance(value, list) else [value]
        for selected in values:
            if isinstance(selected, dict):
                self._emit(self._with_raw(deepcopy(selected), raw))
            else:
                self._emit({"value": deepcopy(selected)})


class _JsonlParser(RecordParser):
    __slots__ = ("_strict",)

    def __init__(self, keep_raw: bool, options: Mapping[str, object]) -> None:
        super().__init__("jsonl", keep_raw)
        self._strict = _bool_option(options, "strict", False, self.kind)

    def _process_line(self, line: str) -> None:
        if not line.strip():
            return
        try:
            value = _load_exact_json(line)
        except (json.JSONDecodeError, SampleError, ValueError, RecursionError):
            if self._strict:
                self._set_run_error(
                    "jsonl: malformed line under strict mode", malformed=True
                )
            else:
                self._emit_error("jsonl: malformed line", line)
            return
        record: JsonObject = (
            deepcopy(value) if isinstance(value, dict) else {"value": deepcopy(value)}
        )
        self._emit(self._with_raw(record, line))


class _RegexParser(RecordParser):
    __slots__ = ("_budget", "_document", "_multiline", "_on_nomatch", "_regex")

    def __init__(self, keep_raw: bool, options: Mapping[str, object]) -> None:
        super().__init__("regex", keep_raw)
        pattern = _string_option(options, "pattern", "", self.kind)
        if not pattern:
            raise ParserError("regex: option 'pattern' is required")
        self._multiline = _bool_option(options, "multiline", False, self.kind)
        self._on_nomatch = _string_option(options, "on_nomatch", "skip", self.kind)
        if self._on_nomatch not in {"skip", "raw", "error"}:
            raise ParserError("regex: on_nomatch must be 'skip', 'raw', or 'error'")
        self._budget = _integer_option(options, "budget", 0, self.kind)
        if self._budget < 0:
            raise ParserError("regex: budget must be non-negative")
        try:
            self._regex = BudgetRegex(pattern, multiline=self._multiline)
        except RegexCompileError as error:
            raise ParserError(
                f"regex: pattern does not compile: {error.message}"
            ) from error
        self._document: list[str] = []

    @property
    def can_checkpoint_stream_progress(self) -> bool:
        # Multiline mode is a whole-document parser: every physical line is
        # retained until finish(), so a long-lived source must keep charging
        # all bytes against the same parser-work window.
        return not self._multiline and super().can_checkpoint_stream_progress

    def _process_line(self, line: str) -> None:
        if self._multiline:
            self._document.append(line + "\n")
        else:
            self._apply(line)

    def _process_tail(self, tail: str) -> None:
        if self._multiline:
            self._document.append(tail)
            self._apply("".join(self._document))
        elif tail:
            self._process_line(tail)

    def _apply(self, text: str) -> None:
        match = self._regex.search(text, self._budget)
        if match.budget_exceeded:
            self._set_run_error("regex: pattern too slow (budget exhausted)")
            return
        if not match.matched:
            if self._on_nomatch == "skip":
                self._skipped += 1
            elif self._on_nomatch == "raw":
                self._emit({"line": text})
            else:
                self._emit_error("regex: no match", text)
            return
        record: JsonObject = (
            dict(match.named) if match.named else {"match": match.matched_text}
        )
        self._emit(self._with_raw(record, text))


class _KvParser(RecordParser):
    __slots__ = ("_pair_separator", "_separator", "_unquote")

    def __init__(self, keep_raw: bool, options: Mapping[str, object]) -> None:
        super().__init__("kv", keep_raw)
        self._separator = _string_option(options, "sep", "=", self.kind)
        self._pair_separator = _string_option(options, "pair_sep", "\n", self.kind)
        self._unquote = _bool_option(options, "unquote", False, self.kind)
        if not self._separator:
            raise ParserError("kv: sep must not be empty")
        if not self._pair_separator:
            raise ParserError("kv: pair_sep must not be empty")

    def _process_line(self, line: str) -> None:
        pairs = (
            [line] if self._pair_separator == "\n" else line.split(self._pair_separator)
        )
        record: JsonObject = {}
        for pair in pairs:
            if not pair.strip():
                continue
            if self._separator not in pair:
                self._skipped += 1
                continue
            key, value = pair.split(self._separator, 1)
            if (
                self._unquote
                and len(value) >= 2
                and value[0] in {'"', "'"}
                and value[-1] == value[0]
            ):
                value = value[1:-1]
            record[key] = value
        if record:
            self._emit(self._with_raw(record, line))


def _signed_i64(value: str) -> int | None:
    if not value or value[0] in {"+", "-"} and len(value) == 1:
        return None
    unsigned = value[1:] if value[0] in {"+", "-"} else value
    if not unsigned.isascii() or not unsigned.isdecimal():
        return None
    try:
        parsed = int(value)
    except (ValueError, MemoryError):
        return None
    return parsed if -(2**63) <= parsed <= _MAX_I64 else None


class _ProcParser(RecordParser):
    __slots__ = ("_format",)

    def __init__(self, keep_raw: bool, options: Mapping[str, object]) -> None:
        super().__init__("proc", keep_raw)
        self._format = _string_option(options, "format", "", self.kind)
        if self._format not in {"stat", "meminfo"}:
            raise ParserError("proc: format must be 'stat' or 'meminfo'")

    def _process_line(self, line: str) -> None:
        if self._format == "meminfo":
            self._parse_meminfo(line)
        else:
            self._parse_stat(line)

    def _parse_meminfo(self, line: str) -> None:
        if ":" not in line or line.startswith(":"):
            self._emit_error("proc/meminfo: format violation (missing 'key:')", line)
            return
        name, remainder = line.split(":", 1)
        fields = remainder.split()
        if not fields:
            self._emit_error("proc/meminfo: format violation (missing value)", line)
            return
        value = _signed_i64(fields[0])
        if value is None:
            self._emit_error("proc/meminfo: format violation (non-numeric value)", line)
            return
        record: JsonObject = {"name": name, "value": value}
        if len(fields) > 1:
            record["unit"] = fields[1]
        self._emit(self._with_raw(record, line))

    def _parse_stat(self, line: str) -> None:
        opened = line.find("(")
        closed = line.rfind(")")
        if opened < 0 or closed <= opened:
            self._emit_error("proc/stat: format violation (no (comm) field)", line)
            return
        pid = _signed_i64(line[:opened].strip())
        if pid is None:
            self._emit_error("proc/stat: format violation (bad pid)", line)
            return
        fields = line[closed + 1 :].split()
        if len(fields) < 2:
            self._emit_error("proc/stat: format violation (missing state/ppid)", line)
            return
        ppid = _signed_i64(fields[1])
        if ppid is None:
            self._emit_error("proc/stat: format violation (bad ppid)", line)
            return
        self._emit(
            self._with_raw(
                {
                    "pid": pid,
                    "comm": line[opened + 1 : closed],
                    "state": fields[0],
                    "ppid": ppid,
                },
                line,
            )
        )


class _PassthroughParser(RecordParser):
    def __init__(self, keep_raw: bool, options: Mapping[str, object]) -> None:
        del options
        super().__init__("passthrough", keep_raw)

    def feed_record(self, record: object) -> None:
        self._require_active()
        try:
            copied = _copy_exact_json(record, "$")
        except (SampleError, RecursionError):
            self._emit_error(
                "passthrough: non-conforming record (not exact finite JSON object)",
                _safe_raw(record),
            )
            return
        if not isinstance(copied, dict):
            self._emit_error(
                "passthrough: non-conforming record (not an object)",
                _safe_raw(record),
            )
            return
        self._emit(cast(JsonObject, copied))

    def _process_line(self, line: str) -> None:
        self._emit_error("passthrough: non-conforming record (raw text)", line)


__all__ = [
    "DEFAULT_MAX_PARSE_BYTES",
    "MAX_PARSE_BYTES",
    "PARSER_KINDS",
    "STRUCTURED_PARSER_KINDS",
    "IncrementalParserSanitizer",
    "ParseOutcome",
    "ParserError",
    "ParserPipeline",
    "ParserSpec",
    "RecordParser",
    "default_keep_raw",
    "is_parser_kind",
    "make_error_record",
    "parse_bytes",
    "sanitize_for_parsing",
]

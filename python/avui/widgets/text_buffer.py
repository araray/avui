"""Bounded multiline text storage and wrap caching (AVUI-WID-015)."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from enum import Enum

from avui.errors import ArgumentError, LifecycleError
from avui.text import (
    REPLACEMENT_CHAR,
    Utf8Decoder,
    grapheme_count,
    grapheme_width,
    graphemes,
    sanitize,
)
from avui.text._unicode import scalar_text

DEFAULT_TEXT_LINE_BYTES = 64 * 1024
TEXT_LINE_TRUNCATED = "… [line truncated]"
_TEXT_LINE_TRUNCATED_BYTES = len(TEXT_LINE_TRUNCATED.encode("utf-8"))
_MAX_ESCAPE_BYTES = 128
_MAX_SIGNED_64 = 2**63 - 1
_MAX_UNSIGNED_64 = 2**64 - 1
_APPEND_BATCH_BYTES = 4096
_INPUT_CHUNK_BYTES = 64 * 1024
_INPUT_CHUNK_CHARACTERS = 4096
_MAX_TEXT_BUFFER_LINES = 1_100_001
_MAX_TEXT_LINE_BYTES = 256 * 1024 * 1024 + 4096
_MAX_TEXT_BUFFER_OBSERVERS = 4096
_MAX_TEXT_WRAP_CACHE_ENTRIES = _MAX_TEXT_BUFFER_LINES


def _text_buffer_argument(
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


def _bounded_nonnegative(
    value: int,
    label: str,
    maximum: int,
    *,
    parameter: str,
    source: str,
) -> None:
    if type(value) is not int or not 0 <= value <= maximum:
        raise _text_buffer_argument(
            f"{label} must be an integer in range 0..{maximum}",
            parameter,
            source,
            context={"minimum": 0, "maximum": maximum},
        )


def _bounded_text(
    value: str,
    label: str,
    maximum: int,
    *,
    parameter: str,
    source: str,
) -> str:
    if type(value) is not str:
        raise _text_buffer_argument(
            f"{label} must be a string",
            parameter,
            source,
        )
    normalized = scalar_text(value)
    encoded_length = len(normalized.encode("utf-8"))
    if encoded_length > maximum:
        raise _text_buffer_argument(
            f"{label} exceeds {maximum} UTF-8 bytes",
            parameter,
            source,
            context={"maximum_bytes": maximum, "actual_bytes": encoded_length},
        )
    return normalized


def _validate_source(value: str | bytes, parameter: str, source: str) -> None:
    if type(value) not in (str, bytes):
        raise _text_buffer_argument(
            f"{parameter} must be a string or bytes",
            parameter,
            source,
        )


def _next_counter(value: int, resource: str, source: str) -> int:
    if value >= _MAX_UNSIGNED_64:
        raise LifecycleError(
            f"{resource} exhausted its unsigned 64-bit domain",
            code="runtime.text_buffer_counter_exhausted",
            source=source,
            context={"resource": resource, "maximum": _MAX_UNSIGNED_64},
            remediation="Create a fresh text buffer or wrap cache.",
        )
    return value + 1


def _add_counter(value: int, amount: int, resource: str, source: str) -> int:
    if amount > _MAX_UNSIGNED_64 - value:
        raise LifecycleError(
            f"{resource} exhausted its unsigned 64-bit domain",
            code="runtime.text_buffer_counter_exhausted",
            source=source,
            context={"resource": resource, "maximum": _MAX_UNSIGNED_64},
            remediation="Create a fresh text buffer or wrap cache.",
        )
    return value + amount


class TextWrap(str, Enum):
    NONE = "none"
    CHAR = "char"
    WORD = "word"


class TextAlign(str, Enum):
    LEFT = "left"
    CENTER = "center"
    RIGHT = "right"


@dataclass(frozen=True, slots=True)
class TextBufferConfig:
    max_lines: int = 10_000
    max_line_bytes: int = DEFAULT_TEXT_LINE_BYTES

    def __post_init__(self) -> None:
        source = "avui.widgets.TextBufferConfig"
        _bounded_nonnegative(
            self.max_lines,
            "text buffer max_lines",
            _MAX_TEXT_BUFFER_LINES,
            parameter="max_lines",
            source=source,
        )
        _bounded_nonnegative(
            self.max_line_bytes,
            "text buffer max_line_bytes",
            _MAX_TEXT_LINE_BYTES,
            parameter="max_line_bytes",
            source=source,
        )
        if self.max_lines == 0:
            raise _text_buffer_argument(
                "text buffer max_lines must be positive",
                "max_lines",
                source,
                context={"minimum": 1, "maximum": _MAX_TEXT_BUFFER_LINES},
            )
        if self.max_line_bytes < _TEXT_LINE_TRUNCATED_BYTES:
            raise _text_buffer_argument(
                "text buffer max_line_bytes must fit the truncation marker",
                "max_line_bytes",
                source,
                context={
                    "minimum": _TEXT_LINE_TRUNCATED_BYTES,
                    "maximum": _MAX_TEXT_LINE_BYTES,
                },
            )


@dataclass(frozen=True, slots=True)
class TextLine:
    id: int = 0
    revision: int = 0
    bytes: str = ""
    truncated: bool = False

    def __post_init__(self) -> None:
        source = "avui.widgets.TextLine"
        _bounded_nonnegative(
            self.id,
            "text line id",
            _MAX_UNSIGNED_64,
            parameter="id",
            source=source,
        )
        _bounded_nonnegative(
            self.revision,
            "text line revision",
            _MAX_UNSIGNED_64,
            parameter="revision",
            source=source,
        )
        if type(self.truncated) is not bool:
            raise _text_buffer_argument(
                "text line truncated flag must be a boolean",
                "truncated",
                source,
            )
        normalized = _bounded_text(
            self.bytes,
            "text line bytes",
            _MAX_TEXT_LINE_BYTES,
            parameter="bytes",
            source=source,
        )
        if normalized != self.bytes:
            object.__setattr__(self, "bytes", normalized)


class TextBufferChangeKind(str, Enum):
    RESET = "reset"
    LINE_MUTATED = "line-mutated"
    LINE_APPENDED = "line-appended"
    LINE_INSERTED = "line-inserted"
    LINE_ERASED = "line-erased"
    LINES_EVICTED = "lines-evicted"


@dataclass(frozen=True, slots=True)
class TextBufferChange:
    kind: TextBufferChangeKind = TextBufferChangeKind.LINE_MUTATED
    line_id: int = 0
    index: int = 0
    count: int = 0

    def __post_init__(self) -> None:
        source = "avui.widgets.TextBufferChange"
        if not isinstance(self.kind, TextBufferChangeKind):
            raise _text_buffer_argument(
                "text buffer change kind must be a TextBufferChangeKind",
                "kind",
                source,
            )
        _bounded_nonnegative(
            self.line_id,
            "text buffer change line_id",
            _MAX_UNSIGNED_64,
            parameter="line_id",
            source=source,
        )
        _bounded_nonnegative(
            self.index,
            "text buffer change index",
            _MAX_SIGNED_64,
            parameter="index",
            source=source,
        )
        _bounded_nonnegative(
            self.count,
            "text buffer change count",
            _MAX_SIGNED_64,
            parameter="count",
            source=source,
        )


@dataclass(frozen=True, slots=True)
class TextBufferPoint:
    line_id: int = 0
    grapheme: int = 0

    def __post_init__(self) -> None:
        source = "avui.widgets.TextBufferPoint"
        _bounded_nonnegative(
            self.line_id,
            "text buffer point line_id",
            _MAX_UNSIGNED_64,
            parameter="line_id",
            source=source,
        )
        _bounded_nonnegative(
            self.grapheme,
            "text buffer point grapheme",
            _MAX_SIGNED_64,
            parameter="grapheme",
            source=source,
        )


class _EscapeState(Enum):
    NORMAL = 0
    ESCAPE = 1
    CSI = 2
    CSI_DROP = 3
    STRING = 4
    STRING_ESCAPE = 5
    NF = 6


@dataclass(slots=True)
class _AppendBatch:
    fragments: list[str]
    byte_length: int = 0

    def append(self, value: str) -> None:
        self.fragments.append(value)
        self.byte_length += len(value.encode("utf-8"))

    def take(self) -> str:
        value = "".join(self.fragments)
        self.fragments.clear()
        self.byte_length = 0
        return value

    def clear(self) -> None:
        self.fragments.clear()
        self.byte_length = 0


Observer = Callable[[TextBufferChange], None]


class TextBuffer:
    """A bounded, observable buffer with stable line identities.

    ``append_bytes`` accepts arbitrarily chunked UTF-8. String inputs are also
    accepted as already-decoded scalar text, which is useful for models and
    editors while preserving the same sanitization path.
    """

    __slots__ = (
        "_config",
        "_decoder",
        "_dropped_lines",
        "_escape_state",
        "_ignore_lf",
        "_line_byte_lengths",
        "_line_index_map",
        "_line_index_valid",
        "_lines",
        "_next_line_id",
        "_next_observer_id",
        "_nul_codepoints",
        "_observers",
        "_pending_escape",
        "_replacement_codepoints",
        "_revision",
        "_truncated_lines",
    )

    def __init__(self, config: TextBufferConfig | None = None) -> None:
        if config is not None and not isinstance(config, TextBufferConfig):
            raise _text_buffer_argument(
                "TextBuffer config must be a TextBufferConfig",
                "config",
                "avui.widgets.TextBuffer",
            )
        self._config = TextBufferConfig() if config is None else config
        self._lines: deque[TextLine] = deque()
        self._line_byte_lengths: dict[int, int] = {}
        self._line_index_map: dict[int, int] = {}
        self._line_index_valid = False
        self._decoder = Utf8Decoder()
        self._escape_state = _EscapeState.NORMAL
        self._pending_escape = ""
        self._ignore_lf = False
        self._next_line_id = 0
        self._revision = 0
        self._dropped_lines = 0
        self._truncated_lines = 0
        self._replacement_codepoints = 0
        self._nul_codepoints = 0
        self._next_observer_id = 1
        self._observers: list[tuple[int, Observer]] = []
        self._reset_storage()

    @property
    def config(self) -> TextBufferConfig:
        return self._config

    @property
    def size(self) -> int:
        return len(self._lines)

    def __len__(self) -> int:
        return self.size

    @property
    def empty(self) -> bool:
        return len(self._lines) == 1 and not self._lines[0].bytes

    def line(self, index: int) -> TextLine:
        if type(index) is not int:
            raise _text_buffer_argument(
                "text buffer line index must be an integer",
                "index",
                "avui.widgets.TextBuffer.line",
            )
        if not 0 <= index < len(self._lines):
            raise _text_buffer_argument(
                "text buffer line index is out of range",
                "index",
                "avui.widgets.TextBuffer.line",
                context={"minimum": 0, "maximum": len(self._lines) - 1},
            )
        return self._lines[index]

    @property
    def back(self) -> TextLine:
        return self._lines[-1]

    def find_line(self, line_id: int) -> int | None:
        _bounded_nonnegative(
            line_id,
            "text buffer line id",
            _MAX_UNSIGNED_64,
            parameter="line_id",
            source="avui.widgets.TextBuffer.find_line",
        )
        if not self._line_index_valid:
            self._line_index_map = {
                line.id: index for index, line in enumerate(self._lines)
            }
            self._line_index_valid = True
        return self._line_index_map.get(line_id)

    def plain_line(self, index: int) -> str:
        return sanitize(self.line(index).bytes)

    @property
    def text(self) -> str:
        return "\n".join(self.plain_line(index) for index in range(self.size))

    @property
    def revision(self) -> int:
        return self._revision

    @property
    def dropped_lines(self) -> int:
        return self._dropped_lines

    @property
    def truncated_lines(self) -> int:
        return self._truncated_lines

    @property
    def replacement_codepoints(self) -> int:
        return self._replacement_codepoints

    @property
    def nul_codepoints(self) -> int:
        return self._nul_codepoints

    @property
    def observer_count(self) -> int:
        return len(self._observers)

    def set_text(self, value: str | bytes) -> None:
        _validate_source(value, "value", "avui.widgets.TextBuffer.set_text")
        self._reset_storage()
        self._bump_revision()
        self._notify(
            TextBufferChange(TextBufferChangeKind.RESET, self._lines[0].id, 0, 1)
        )
        self._append_source(value)
        self.finish_stream()

    def append_bytes(self, value: str | bytes) -> None:
        _validate_source(value, "value", "avui.widgets.TextBuffer.append_bytes")
        self._append_source(value)

    def finish_stream(self) -> None:
        self._append_decoded(self._decoder.finish())
        self._escape_state = _EscapeState.NORMAL
        self._pending_escape = ""

    def consume_front_lines(self, count: int) -> int:
        _bounded_nonnegative(
            count,
            "text buffer consume count",
            _MAX_SIGNED_64,
            parameter="count",
            source="avui.widgets.TextBuffer.consume_front_lines",
        )
        removed = min(count, len(self._lines) - 1)
        if removed == 0:
            return 0
        self._line_index_valid = False
        first_id = self._lines[0].id
        for _ in range(removed):
            removed_line = self._lines.popleft()
            del self._line_byte_lengths[removed_line.id]
        self._dropped_lines = _add_counter(
            self._dropped_lines,
            removed,
            "text buffer dropped-lines counter",
            "avui.widgets.TextBuffer.consume_front_lines",
        )
        self._bump_revision()
        self._notify(
            TextBufferChange(
                TextBufferChangeKind.LINES_EVICTED,
                first_id,
                0,
                removed,
            )
        )
        return removed

    def replace(
        self,
        begin: TextBufferPoint,
        end: TextBufferPoint,
        value: str | bytes,
    ) -> TextBufferPoint:
        source = "avui.widgets.TextBuffer.replace"
        if not isinstance(begin, TextBufferPoint):
            raise _text_buffer_argument(
                "text buffer replace begin must be a TextBufferPoint",
                "begin",
                source,
            )
        if not isinstance(end, TextBufferPoint):
            raise _text_buffer_argument(
                "text buffer replace end must be a TextBufferPoint",
                "end",
                source,
            )
        _validate_source(value, "value", source)
        begin_index = self.find_line(begin.line_id)
        end_index = self.find_line(end.line_id)
        if begin_index is None:
            raise _text_buffer_argument(
                "text buffer replace begin refers to an evicted line",
                "begin",
                source,
                context={"line_id": begin.line_id},
            )
        if end_index is None:
            raise _text_buffer_argument(
                "text buffer replace end refers to an evicted line",
                "end",
                source,
                context={"line_id": end.line_id},
            )
        if end_index < begin_index or (
            end_index == begin_index and end.grapheme < begin.grapheme
        ):
            begin, end = end, begin
            begin_index, end_index = end_index, begin_index

        first_clusters = graphemes(self.plain_line(begin_index))
        last_clusters = (
            first_clusters
            if begin_index == end_index
            else graphemes(self.plain_line(end_index))
        )
        begin_grapheme = min(begin.grapheme, len(first_clusters))
        end_grapheme = min(end.grapheme, len(last_clusters))

        inserted = TextBuffer(self._config)
        inserted.set_text(value)
        self._dropped_lines = _add_counter(
            self._dropped_lines,
            inserted.dropped_lines,
            "text buffer dropped-lines counter",
            source,
        )
        self._truncated_lines = _add_counter(
            self._truncated_lines,
            inserted.truncated_lines,
            "text buffer truncated-lines counter",
            source,
        )
        self._replacement_codepoints = _add_counter(
            self._replacement_codepoints,
            inserted.replacement_codepoints,
            "text buffer replacement-codepoints counter",
            source,
        )
        self._nul_codepoints = _add_counter(
            self._nul_codepoints,
            inserted.nul_codepoints,
            "text buffer NUL-codepoints counter",
            source,
        )
        if inserted.dropped_lines:
            self._notify(
                TextBufferChange(
                    TextBufferChangeKind.LINES_EVICTED,
                    0,
                    0,
                    inserted.dropped_lines,
                )
            )
        replacement = [
            inserted.plain_line(index) for index in range(inserted.size)
        ]
        replacement_truncated = [
            inserted.line(index).truncated for index in range(inserted.size)
        ]
        inserted_line_count = len(replacement) - 1
        if inserted_line_count > _MAX_UNSIGNED_64 - self._next_line_id:
            raise LifecycleError(
                "text line identity domain cannot fit the replacement",
                code="runtime.text_buffer_counter_exhausted",
                source=source,
                context={
                    "resource": "text line id",
                    "required": inserted_line_count,
                    "remaining": _MAX_UNSIGNED_64 - self._next_line_id,
                },
                remediation="Create a fresh text buffer before replacing text.",
            )
        if (
            len(replacement) == 1
            and not replacement[0]
            and begin_index == end_index
            and begin_grapheme == end_grapheme
        ):
            return TextBufferPoint(begin.line_id, begin_grapheme)

        prefix = "".join(first_clusters[:begin_grapheme])
        suffix = "".join(last_clusters[end_grapheme:])
        replacement[0] = prefix + replacement[0]
        result_grapheme = grapheme_count(
            replacement[0] if len(replacement) == 1 else replacement[-1]
        )
        replacement[-1] += suffix

        erased_begin = begin_index + 1
        erased_count = end_index - begin_index
        # Observers may rebuild the index inside any notification. Every
        # subsequent structural change must invalidate it again.
        for _ in range(erased_count):
            erased_id = self._lines[erased_begin].id
            del self._lines[erased_begin]
            del self._line_byte_lengths[erased_id]
            self._line_index_valid = False
            self._bump_revision()
            self._notify(
                TextBufferChange(
                    TextBufferChangeKind.LINE_ERASED,
                    erased_id,
                    erased_begin,
                    1,
                )
            )

        retained = self._lines[begin_index]
        bounded, newly_truncated = _bounded_line(
            replacement[0], self._config.max_line_bytes
        )
        first_truncated = replacement_truncated[0] or newly_truncated
        if newly_truncated and not replacement_truncated[0]:
            self._truncated_lines = _add_counter(
                self._truncated_lines,
                1,
                "text buffer truncated-lines counter",
                source,
            )
        retained = TextLine(
            retained.id,
            _next_counter(retained.revision, "text line revision", source),
            bounded,
            first_truncated,
        )
        self._lines[begin_index] = retained
        self._line_byte_lengths[retained.id] = len(bounded.encode("utf-8"))
        self._bump_revision()
        self._notify(
            TextBufferChange(
                TextBufferChangeKind.LINE_MUTATED,
                retained.id,
                begin_index,
                1,
            )
        )

        result_line_id = retained.id
        insert_index = begin_index + 1
        for replacement_index, fragment in enumerate(replacement[1:], start=1):
            bounded, newly_truncated = _bounded_line(
                fragment, self._config.max_line_bytes
            )
            truncated = (
                replacement_truncated[replacement_index] or newly_truncated
            )
            if newly_truncated and not replacement_truncated[replacement_index]:
                self._truncated_lines = _add_counter(
                    self._truncated_lines,
                    1,
                    "text buffer truncated-lines counter",
                    source,
                )
            line_id = self._take_line_id()
            self._lines.insert(
                insert_index, TextLine(line_id, 1, bounded, truncated)
            )
            self._line_index_valid = False
            self._line_byte_lengths[line_id] = len(bounded.encode("utf-8"))
            self._bump_revision()
            self._notify(
                TextBufferChange(
                    TextBufferChangeKind.LINE_INSERTED,
                    line_id,
                    insert_index,
                    1,
                )
            )
            result_line_id = line_id
            insert_index += 1

        while len(self._lines) > self._config.max_lines:
            evicted = self._lines.popleft()
            del self._line_byte_lengths[evicted.id]
            self._line_index_valid = False
            self._dropped_lines = _add_counter(
                self._dropped_lines,
                1,
                "text buffer dropped-lines counter",
                source,
            )
            self._bump_revision()
            self._notify(
                TextBufferChange(
                    TextBufferChangeKind.LINES_EVICTED,
                    evicted.id,
                    0,
                    1,
                )
            )

        result_index = self.find_line(result_line_id)
        if result_index is None:
            return TextBufferPoint(self._lines[0].id, 0)
        result_grapheme = min(
            result_grapheme, grapheme_count(self.plain_line(result_index))
        )
        return TextBufferPoint(result_line_id, result_grapheme)

    def add_observer(self, observer: Observer) -> int:
        if not callable(observer):
            raise _text_buffer_argument(
                "text buffer observer must be callable",
                "observer",
                "avui.widgets.TextBuffer.add_observer",
            )
        if len(self._observers) >= _MAX_TEXT_BUFFER_OBSERVERS:
            raise LifecycleError(
                "text buffer observer capacity is exhausted",
                code="runtime.text_buffer_observer_capacity",
                source="avui.widgets.TextBuffer.add_observer",
                context={"maximum": _MAX_TEXT_BUFFER_OBSERVERS},
                remediation="Remove an existing observer before adding another.",
            )
        observer_id = self._next_observer_id
        self._next_observer_id = _next_counter(
            self._next_observer_id,
            "text buffer observer id",
            "avui.widgets.TextBuffer.add_observer",
        )
        self._observers.append((observer_id, observer))
        return observer_id

    def remove_observer(self, observer_id: int) -> bool:
        _bounded_nonnegative(
            observer_id,
            "text buffer observer id",
            _MAX_UNSIGNED_64,
            parameter="observer_id",
            source="avui.widgets.TextBuffer.remove_observer",
        )
        for index, (candidate, _observer) in enumerate(self._observers):
            if candidate == observer_id:
                del self._observers[index]
                return True
        return False

    def _reset_storage(self) -> None:
        line = TextLine(self._take_line_id())
        self._lines.clear()
        self._line_byte_lengths.clear()
        self._line_index_valid = False
        self._lines.append(line)
        self._line_byte_lengths[line.id] = 0
        self._decoder = Utf8Decoder()
        self._escape_state = _EscapeState.NORMAL
        self._pending_escape = ""
        self._ignore_lf = False

    def _append_source(self, value: str | bytes) -> None:
        if type(value) is bytes:
            for offset in range(0, len(value), _INPUT_CHUNK_BYTES):
                decoded = self._decoder.feed(value[offset : offset + _INPUT_CHUNK_BYTES])
                self._append_decoded(decoded)
            return
        assert isinstance(value, str)
        for offset in range(0, len(value), _INPUT_CHUNK_CHARACTERS):
            fragment = scalar_text(value[offset : offset + _INPUT_CHUNK_CHARACTERS])
            self._append_decoded(self._decoder.feed(fragment.encode("utf-8")))

    def _append_decoded(self, decoded: str) -> None:
        batch = _AppendBatch([])
        for character in decoded:
            if character == "\0":
                character = REPLACEMENT_CHAR
                next_nul = _next_counter(
                    self._nul_codepoints,
                    "text buffer NUL-codepoints counter",
                    "avui.widgets.TextBuffer.append_bytes",
                )
                next_replacement = _next_counter(
                    self._replacement_codepoints,
                    "text buffer replacement-codepoints counter",
                    "avui.widgets.TextBuffer.append_bytes",
                )
                self._nul_codepoints = next_nul
                self._replacement_codepoints = next_replacement
            elif character == REPLACEMENT_CHAR:
                self._replacement_codepoints = _next_counter(
                    self._replacement_codepoints,
                    "text buffer replacement-codepoints counter",
                    "avui.widgets.TextBuffer.append_bytes",
                )
            self._append_filtered(ord(character), character, batch)
            if batch.byte_length >= _APPEND_BATCH_BYTES:
                self._flush_append(batch)
        self._flush_append(batch)

    def _append_filtered(
        self, codepoint: int, encoded: str, batch: _AppendBatch
    ) -> None:
        ascii_value = codepoint if codepoint <= 0x7F else 0xFF
        state = self._escape_state
        if state is _EscapeState.NORMAL:
            if codepoint == 0x1B:
                self._escape_state = _EscapeState.ESCAPE
                return
            self._append_plain(codepoint, encoded, batch)
            return
        if state is _EscapeState.ESCAPE:
            if codepoint == 0x1B:
                return
            if codepoint == ord("["):
                self._escape_state = _EscapeState.CSI
                self._pending_escape = "\x1b["
                return
            if codepoint in map(ord, ("]", "P", "X", "^", "_")):
                self._escape_state = _EscapeState.STRING
                return
            if 0x20 <= ascii_value <= 0x2F:
                self._escape_state = _EscapeState.NF
                return
            if 0x30 <= ascii_value <= 0x7E:
                self._escape_state = _EscapeState.NORMAL
                return
            self._escape_state = _EscapeState.NORMAL
            self._append_filtered(codepoint, encoded, batch)
            return
        if state is _EscapeState.CSI:
            if 0x30 <= ascii_value <= 0x3F or 0x20 <= ascii_value <= 0x2F:
                pending_bytes = len(self._pending_escape.encode("utf-8"))
                encoded_bytes = len(encoded.encode("utf-8"))
                if pending_bytes + encoded_bytes <= _MAX_ESCAPE_BYTES:
                    self._pending_escape += encoded
                else:
                    self._pending_escape = ""
                    self._escape_state = _EscapeState.CSI_DROP
                return
            if 0x40 <= ascii_value <= 0x7E:
                if codepoint == ord("m"):
                    self._pending_escape += encoded
                    batch.append(self._pending_escape)
                self._pending_escape = ""
                self._escape_state = _EscapeState.NORMAL
                return
            self._pending_escape = ""
            self._escape_state = _EscapeState.CSI_DROP
            return
        if state is _EscapeState.CSI_DROP:
            if 0x40 <= ascii_value <= 0x7E:
                self._escape_state = _EscapeState.NORMAL
            return
        if state is _EscapeState.STRING:
            if codepoint == 0x07:
                self._escape_state = _EscapeState.NORMAL
            elif codepoint == 0x1B:
                self._escape_state = _EscapeState.STRING_ESCAPE
            return
        if state is _EscapeState.STRING_ESCAPE:
            if codepoint == ord("\\"):
                self._escape_state = _EscapeState.NORMAL
            elif codepoint != 0x1B:
                self._escape_state = _EscapeState.STRING
            return
        if state is _EscapeState.NF:
            if 0x30 <= ascii_value <= 0x7E:
                self._escape_state = _EscapeState.NORMAL
            elif not 0x20 <= ascii_value <= 0x2F:
                self._escape_state = _EscapeState.NORMAL
                self._append_filtered(codepoint, encoded, batch)

    def _append_plain(
        self, codepoint: int, encoded: str, batch: _AppendBatch
    ) -> None:
        if codepoint == ord("\n") and self._ignore_lf:
            self._ignore_lf = False
            return
        self._ignore_lf = False
        if codepoint in (ord("\r"), ord("\n")):
            self._flush_append(batch)
            self._ignore_lf = codepoint == ord("\r")
            self._start_line()
            return
        if not self._lines[-1].truncated:
            batch.append(encoded)

    def _flush_append(self, batch: _AppendBatch) -> None:
        if not batch.fragments:
            return
        current = self._lines[-1]
        if current.truncated:
            batch.clear()
            return
        fragment = batch.take()
        candidate = current.bytes + fragment
        if self._line_byte_lengths[current.id] + len(fragment.encode("utf-8")) > (
            self._config.max_line_bytes
        ):
            self._truncate_current(candidate)
            return
        self._lines[-1] = TextLine(
            current.id,
            _next_counter(
                current.revision,
                "text line revision",
                "avui.widgets.TextBuffer.append_bytes",
            ),
            candidate,
            False,
        )
        self._line_byte_lengths[current.id] = len(candidate.encode("utf-8"))
        self._mutate_line()

    def _truncate_current(self, candidate: str) -> None:
        current = self._lines[-1]
        if current.truncated:
            return
        prefix = _utf8_prefix(
            candidate,
            self._config.max_line_bytes - _TEXT_LINE_TRUNCATED_BYTES,
        )
        self._lines[-1] = TextLine(
            current.id,
            _next_counter(
                current.revision,
                "text line revision",
                "avui.widgets.TextBuffer.append_bytes",
            ),
            prefix + TEXT_LINE_TRUNCATED,
            True,
        )
        self._line_byte_lengths[current.id] = len(
            self._lines[-1].bytes.encode("utf-8")
        )
        self._truncated_lines = _next_counter(
            self._truncated_lines,
            "text buffer truncated-lines counter",
            "avui.widgets.TextBuffer.append_bytes",
        )
        self._mutate_line()

    def _mutate_line(self) -> None:
        self._bump_revision()
        current = self._lines[-1]
        self._notify(
            TextBufferChange(
                TextBufferChangeKind.LINE_MUTATED,
                current.id,
                len(self._lines) - 1,
                1,
            )
        )

    def _start_line(self) -> None:
        line = TextLine(self._take_line_id())
        if len(self._lines) == self._config.max_lines:
            evicted = self._lines.popleft()
            del self._line_byte_lengths[evicted.id]
            self._line_index_valid = False
            self._dropped_lines = _next_counter(
                self._dropped_lines,
                "text buffer dropped-lines counter",
                "avui.widgets.TextBuffer.append_bytes",
            )
            self._bump_revision()
            self._notify(
                TextBufferChange(
                    TextBufferChangeKind.LINES_EVICTED,
                    evicted.id,
                    0,
                    1,
                )
            )
        self._lines.append(line)
        self._line_byte_lengths[line.id] = 0
        if self._line_index_valid:
            self._line_index_map[line.id] = len(self._lines) - 1
        self._bump_revision()
        current = self._lines[-1]
        self._notify(
            TextBufferChange(
                TextBufferChangeKind.LINE_APPENDED,
                current.id,
                len(self._lines) - 1,
                1,
            )
        )

    def _notify(self, change: TextBufferChange) -> None:
        for _observer_id, observer in tuple(self._observers):
            observer(change)

    def _take_line_id(self) -> int:
        line_id = self._next_line_id
        self._next_line_id = _next_counter(
            line_id,
            "text line id",
            "avui.widgets.TextBuffer",
        )
        return line_id

    def _bump_revision(self) -> None:
        self._revision = _next_counter(
            self._revision,
            "text buffer revision",
            "avui.widgets.TextBuffer",
        )


def _utf8_prefix(value: str, byte_limit: int) -> str:
    used = 0
    output: list[str] = []
    for cluster in graphemes(value):
        encoded = len(cluster.encode("utf-8"))
        if used + encoded > byte_limit:
            break
        output.append(cluster)
        used += encoded
    return "".join(output)


def _bounded_line(value: str, max_bytes: int) -> tuple[str, bool]:
    normalized = scalar_text(value)
    if len(normalized.encode("utf-8")) <= max_bytes:
        return normalized, False
    prefix = _utf8_prefix(normalized, max_bytes - _TEXT_LINE_TRUNCATED_BYTES)
    return prefix + TEXT_LINE_TRUNCATED, True


@dataclass(frozen=True, slots=True)
class WrappedTextRow:
    text: str
    grapheme_start: int = 0
    grapheme_end: int = 0

    def __post_init__(self) -> None:
        source = "avui.widgets.WrappedTextRow"
        normalized = _bounded_text(
            self.text,
            "wrapped text row text",
            _MAX_TEXT_LINE_BYTES,
            parameter="text",
            source=source,
        )
        if normalized != self.text:
            object.__setattr__(self, "text", normalized)
        _bounded_nonnegative(
            self.grapheme_start,
            "wrapped row grapheme_start",
            _MAX_SIGNED_64,
            parameter="grapheme_start",
            source=source,
        )
        _bounded_nonnegative(
            self.grapheme_end,
            "wrapped row grapheme_end",
            _MAX_SIGNED_64,
            parameter="grapheme_end",
            source=source,
        )
        if self.grapheme_end < self.grapheme_start:
            raise _text_buffer_argument(
                "wrapped row grapheme range must be ordered",
                "grapheme_end",
                source,
                context={"grapheme_start": self.grapheme_start},
            )


@dataclass(frozen=True, slots=True)
class TextWrapCacheStats:
    hits: int = 0
    misses: int = 0
    line_invalidations: int = 0
    layout_invalidations: int = 0

    def __post_init__(self) -> None:
        source = "avui.widgets.TextWrapCacheStats"
        _bounded_nonnegative(
            self.hits,
            "text wrap cache hits",
            _MAX_UNSIGNED_64,
            parameter="hits",
            source=source,
        )
        _bounded_nonnegative(
            self.misses,
            "text wrap cache misses",
            _MAX_UNSIGNED_64,
            parameter="misses",
            source=source,
        )
        _bounded_nonnegative(
            self.line_invalidations,
            "text wrap cache line_invalidations",
            _MAX_UNSIGNED_64,
            parameter="line_invalidations",
            source=source,
        )
        _bounded_nonnegative(
            self.layout_invalidations,
            "text wrap cache layout_invalidations",
            _MAX_UNSIGNED_64,
            parameter="layout_invalidations",
            source=source,
        )


@dataclass(frozen=True, slots=True)
class _WrapEntry:
    revision: int
    rows: tuple[WrappedTextRow, ...]


class TextWrapCache:
    """One-layout wrap cache keyed by stable line identity and revision."""

    __slots__ = (
        "_content_width",
        "_entries",
        "_hits",
        "_layout_invalidations",
        "_line_invalidations",
        "_misses",
        "_wrap",
    )

    def __init__(self) -> None:
        self._wrap = TextWrap.WORD
        self._content_width = 0
        self._entries: dict[int, _WrapEntry] = {}
        self._hits = 0
        self._misses = 0
        self._line_invalidations = 0
        self._layout_invalidations = 0

    @property
    def wrap(self) -> TextWrap:
        return self._wrap

    @property
    def content_width(self) -> int:
        return self._content_width

    @property
    def stats(self) -> TextWrapCacheStats:
        return TextWrapCacheStats(
            self._hits,
            self._misses,
            self._line_invalidations,
            self._layout_invalidations,
        )

    @property
    def entry_count(self) -> int:
        return len(self._entries)

    def set_layout(self, wrap: TextWrap, content_width: int) -> None:
        if not isinstance(wrap, TextWrap):
            raise _text_buffer_argument(
                "text wrap layout must use a TextWrap value",
                "wrap",
                "avui.widgets.TextWrapCache.set_layout",
            )
        if type(content_width) is not int or not -(2**31) <= content_width < 2**31:
            raise _text_buffer_argument(
                "text wrap content width must be a signed 32-bit integer",
                "content_width",
                "avui.widgets.TextWrapCache.set_layout",
                context={"minimum": -(2**31), "maximum": 2**31 - 1},
            )
        width = max(content_width, 0)
        if self._wrap is wrap and self._content_width == width:
            return
        next_invalidations = _next_counter(
            self._layout_invalidations,
            "text wrap cache layout-invalidations counter",
            "avui.widgets.TextWrapCache.set_layout",
        )
        self._wrap = wrap
        self._content_width = width
        self._entries.clear()
        self._layout_invalidations = next_invalidations

    def rows(self, line: TextLine, plain_text: str | None = None) -> tuple[WrappedTextRow, ...]:
        """Use caller-supplied plain text or sanitize the source on a cache miss."""
        if not isinstance(line, TextLine):
            raise _text_buffer_argument(
                "text wrap cache requires a TextLine",
                "line",
                "avui.widgets.TextWrapCache.rows",
            )
        if plain_text is not None and type(plain_text) is not str:
            raise _text_buffer_argument(
                "text wrap cache plain text must be a string",
                "plain_text",
                "avui.widgets.TextWrapCache.rows",
            )
        found = self._entries.get(line.id)
        if found is not None and found.revision == line.revision:
            self._hits = _next_counter(
                self._hits,
                "text wrap cache hits counter",
                "avui.widgets.TextWrapCache.rows",
            )
            return found.rows
        owned_text = _bounded_text(
            sanitize(line.bytes) if plain_text is None else plain_text,
            "text wrap cache plain text",
            _MAX_TEXT_LINE_BYTES,
            parameter="plain_text",
            source="avui.widgets.TextWrapCache.rows",
        )
        entry = _WrapEntry(line.revision, self._compute(owned_text))
        next_misses = _next_counter(
            self._misses,
            "text wrap cache misses counter",
            "avui.widgets.TextWrapCache.rows",
        )
        if found is None and len(self._entries) >= _MAX_TEXT_WRAP_CACHE_ENTRIES:
            del self._entries[next(iter(self._entries))]
            self._line_invalidations = _next_counter(
                self._line_invalidations,
                "text wrap cache line-invalidations counter",
                "avui.widgets.TextWrapCache.rows",
            )
        self._entries[line.id] = entry
        self._misses = next_misses
        return entry.rows

    def invalidate_line(self, line_id: int) -> None:
        _bounded_nonnegative(
            line_id,
            "text wrap cache line id",
            _MAX_UNSIGNED_64,
            parameter="line_id",
            source="avui.widgets.TextWrapCache.invalidate_line",
        )
        if line_id in self._entries:
            next_invalidations = _next_counter(
                self._line_invalidations,
                "text wrap cache line-invalidations counter",
                "avui.widgets.TextWrapCache.invalidate_line",
            )
            del self._entries[line_id]
            self._line_invalidations = next_invalidations

    def retain_lines(self, line_ids: Collection[int]) -> int:
        """Discard entries whose stable IDs are no longer retained."""

        source = "avui.widgets.TextWrapCache.retain_lines"
        if isinstance(line_ids, (str, bytes)) or not isinstance(
            line_ids, Collection
        ):
            raise _text_buffer_argument(
                "text wrap retained line IDs must be a collection",
                "line_ids",
                source,
            )
        retained: set[int] = set()
        try:
            iterator = iter(line_ids)
        except Exception as error:
            raise _text_buffer_argument(
                "text wrap retained line IDs could not be read safely",
                "line_ids",
                source,
            ) from error
        for index in range(_MAX_TEXT_WRAP_CACHE_ENTRIES + 1):
            try:
                line_id = next(iterator)
            except StopIteration:
                break
            except Exception as error:
                raise _text_buffer_argument(
                    "text wrap retained line IDs could not be read safely",
                    "line_ids",
                    source,
                ) from error
            if index == _MAX_TEXT_WRAP_CACHE_ENTRIES:
                raise _text_buffer_argument(
                    "text wrap retained line IDs exceed the cache capacity",
                    "line_ids",
                    source,
                    context={"maximum": _MAX_TEXT_WRAP_CACHE_ENTRIES},
                )
            _bounded_nonnegative(
                line_id,
                "text wrap cache retained line id",
                _MAX_UNSIGNED_64,
                parameter="line_ids",
                source=source,
            )
            retained.add(line_id)
        stale = tuple(line_id for line_id in self._entries if line_id not in retained)
        next_invalidations = _add_counter(
            self._line_invalidations,
            len(stale),
            "text wrap cache line-invalidations counter",
            source,
        )
        for line_id in stale:
            del self._entries[line_id]
        self._line_invalidations = next_invalidations
        return len(stale)

    def clear(self) -> None:
        if self._entries:
            next_invalidations = _next_counter(
                self._layout_invalidations,
                "text wrap cache layout-invalidations counter",
                "avui.widgets.TextWrapCache.clear",
            )
            self._entries.clear()
            self._layout_invalidations = next_invalidations

    def _compute(self, value: str) -> tuple[WrappedTextRow, ...]:
        parts = tuple(
            (cluster, max(grapheme_width(cluster), 1), cluster[:1] in (" ", "\t"))
            for cluster in graphemes(value)
        )
        if self._wrap is TextWrap.NONE or self._content_width <= 0 or not parts:
            return (WrappedTextRow(value, 0, len(parts)),)

        output: list[WrappedTextRow] = []
        start = 0
        while start < len(parts):
            end = start
            word_break = start
            cells = 0
            while end < len(parts):
                width = parts[end][1]
                if cells + width > self._content_width:
                    break
                cells += width
                end += 1
                if parts[end - 1][2]:
                    word_break = end
            if end == start:
                end = start + 1
            elif (
                self._wrap is TextWrap.WORD
                and end < len(parts)
                and word_break > start
            ):
                end = word_break
            output.append(
                WrappedTextRow(
                    "".join(part[0] for part in parts[start:end]), start, end
                )
            )
            start = end
            if self._wrap is TextWrap.WORD:
                while start < len(parts) and parts[start][2]:
                    start += 1
        return tuple(output)


__all__ = [
    "DEFAULT_TEXT_LINE_BYTES",
    "TEXT_LINE_TRUNCATED",
    "TextAlign",
    "TextBuffer",
    "TextBufferChange",
    "TextBufferChangeKind",
    "TextBufferConfig",
    "TextBufferPoint",
    "TextLine",
    "TextWrap",
    "TextWrapCache",
    "TextWrapCacheStats",
    "WrappedTextRow",
]

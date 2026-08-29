"""Bounded multiline text storage and wrap caching (AVUI-WID-015)."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Collection
from dataclasses import dataclass
from enum import Enum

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


def _bounded_nonnegative(value: int, name: str, maximum: int) -> None:
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f"{name} must be an integer in range 0..{maximum}")


def _source_bytes(value: str | bytes, name: str) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        return scalar_text(value).encode("utf-8")
    raise TypeError(f"{name} must be a string or bytes")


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
        _bounded_nonnegative(self.max_lines, "text buffer max_lines", _MAX_SIGNED_64)
        _bounded_nonnegative(
            self.max_line_bytes,
            "text buffer max_line_bytes",
            _MAX_SIGNED_64,
        )
        if self.max_lines == 0:
            raise ValueError("text buffer max_lines must be positive")
        if self.max_line_bytes < _TEXT_LINE_TRUNCATED_BYTES:
            raise ValueError(
                "text buffer max_line_bytes must fit the truncation marker"
            )


@dataclass(frozen=True, slots=True)
class TextLine:
    id: int = 0
    revision: int = 0
    bytes: str = ""
    truncated: bool = False

    def __post_init__(self) -> None:
        _bounded_nonnegative(self.id, "text line id", _MAX_UNSIGNED_64)
        _bounded_nonnegative(
            self.revision, "text line revision", _MAX_UNSIGNED_64
        )
        if not isinstance(self.bytes, str):
            raise TypeError("text line bytes must be stored as a string")
        if type(self.truncated) is not bool:
            raise TypeError("text line truncated flag must be a boolean")
        normalized = scalar_text(self.bytes)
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
        if not isinstance(self.kind, TextBufferChangeKind):
            raise TypeError("text buffer change kind must be a TextBufferChangeKind")
        _bounded_nonnegative(self.line_id, "text buffer change line_id", _MAX_UNSIGNED_64)
        _bounded_nonnegative(self.index, "text buffer change index", _MAX_SIGNED_64)
        _bounded_nonnegative(self.count, "text buffer change count", _MAX_SIGNED_64)


@dataclass(frozen=True, slots=True)
class TextBufferPoint:
    line_id: int = 0
    grapheme: int = 0

    def __post_init__(self) -> None:
        _bounded_nonnegative(self.line_id, "text buffer point line_id", _MAX_UNSIGNED_64)
        _bounded_nonnegative(
            self.grapheme, "text buffer point grapheme", _MAX_SIGNED_64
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
            raise TypeError("TextBuffer config must be a TextBufferConfig")
        self._config = config or TextBufferConfig()
        self._lines: deque[TextLine] = deque()
        self._line_byte_lengths: dict[int, int] = {}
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
            raise TypeError("text buffer line index must be an integer")
        if not 0 <= index < len(self._lines):
            raise IndexError("text buffer line index is out of range")
        return self._lines[index]

    @property
    def back(self) -> TextLine:
        return self._lines[-1]

    def find_line(self, line_id: int) -> int | None:
        _bounded_nonnegative(line_id, "text buffer line id", _MAX_UNSIGNED_64)
        for index, line in enumerate(self._lines):
            if line.id == line_id:
                return index
        return None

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
        source = _source_bytes(value, "text buffer replacement")
        self._reset_storage()
        self._bump_revision()
        self._notify(
            TextBufferChange(TextBufferChangeKind.RESET, self._lines[0].id, 0, 1)
        )
        self.append_bytes(source)
        self.finish_stream()

    def append_bytes(self, value: str | bytes) -> None:
        source = _source_bytes(value, "text buffer input")
        self._append_decoded(self._decoder.feed(source))

    def finish_stream(self) -> None:
        self._append_decoded(self._decoder.finish())
        self._escape_state = _EscapeState.NORMAL
        self._pending_escape = ""

    def consume_front_lines(self, count: int) -> int:
        _bounded_nonnegative(count, "text buffer consume count", _MAX_SIGNED_64)
        removed = min(count, len(self._lines) - 1)
        if removed == 0:
            return 0
        first_id = self._lines[0].id
        for _ in range(removed):
            removed_line = self._lines.popleft()
            del self._line_byte_lengths[removed_line.id]
        self._dropped_lines += removed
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
        if not isinstance(begin, TextBufferPoint) or not isinstance(
            end, TextBufferPoint
        ):
            raise TypeError("text buffer replace points must be TextBufferPoint values")
        begin_index = self.find_line(begin.line_id)
        end_index = self.find_line(end.line_id)
        if begin_index is None or end_index is None:
            raise IndexError("text buffer replace point refers to an evicted line")
        if end_index < begin_index or (
            end_index == begin_index and end.grapheme < begin.grapheme
        ):
            begin, end = end, begin
            begin_index, end_index = end_index, begin_index

        first = self.plain_line(begin_index)
        last = self.plain_line(end_index)
        begin_grapheme = min(begin.grapheme, grapheme_count(first))
        end_grapheme = min(end.grapheme, grapheme_count(last))

        inserted = TextBuffer(self._config)
        inserted.set_text(value)
        self._dropped_lines += inserted.dropped_lines
        self._truncated_lines += inserted.truncated_lines
        self._replacement_codepoints += inserted.replacement_codepoints
        self._nul_codepoints += inserted.nul_codepoints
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
        if (
            len(replacement) == 1
            and not replacement[0]
            and begin_index == end_index
            and begin_grapheme == end_grapheme
        ):
            return TextBufferPoint(begin.line_id, begin_grapheme)

        first_clusters = graphemes(first)
        last_clusters = graphemes(last)
        prefix = "".join(first_clusters[:begin_grapheme])
        suffix = "".join(last_clusters[end_grapheme:])
        replacement[0] = prefix + replacement[0]
        result_grapheme = grapheme_count(
            replacement[0] if len(replacement) == 1 else replacement[-1]
        )
        replacement[-1] += suffix

        erased_begin = begin_index + 1
        erased_count = end_index - begin_index
        for _ in range(erased_count):
            erased_id = self._lines[erased_begin].id
            del self._lines[erased_begin]
            del self._line_byte_lengths[erased_id]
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
            self._truncated_lines += 1
        retained = TextLine(
            retained.id,
            self._next_counter(retained.revision, "text line revision"),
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
                self._truncated_lines += 1
            line_id = self._take_line_id()
            self._lines.insert(
                insert_index, TextLine(line_id, 1, bounded, truncated)
            )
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
            self._dropped_lines += 1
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
            raise TypeError("text buffer observer must be callable")
        observer_id = self._next_observer_id
        self._next_observer_id = self._next_counter(
            self._next_observer_id, "text buffer observer id"
        )
        self._observers.append((observer_id, observer))
        return observer_id

    def remove_observer(self, observer_id: int) -> bool:
        _bounded_nonnegative(
            observer_id, "text buffer observer id", _MAX_UNSIGNED_64
        )
        for index, (candidate, _observer) in enumerate(self._observers):
            if candidate == observer_id:
                del self._observers[index]
                return True
        return False

    def _reset_storage(self) -> None:
        self._lines.clear()
        self._line_byte_lengths.clear()
        line = TextLine(self._take_line_id())
        self._lines.append(line)
        self._line_byte_lengths[line.id] = 0
        self._decoder = Utf8Decoder()
        self._escape_state = _EscapeState.NORMAL
        self._pending_escape = ""
        self._ignore_lf = False

    def _append_decoded(self, decoded: str) -> None:
        batch = _AppendBatch([])
        for character in decoded:
            if character == "\0":
                character = REPLACEMENT_CHAR
                self._nul_codepoints += 1
                self._replacement_codepoints += 1
            elif character == REPLACEMENT_CHAR:
                self._replacement_codepoints += 1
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
            self._next_counter(current.revision, "text line revision"),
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
            self._next_counter(current.revision, "text line revision"),
            prefix + TEXT_LINE_TRUNCATED,
            True,
        )
        self._line_byte_lengths[current.id] = len(
            self._lines[-1].bytes.encode("utf-8")
        )
        self._truncated_lines += 1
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
        if len(self._lines) == self._config.max_lines:
            evicted = self._lines.popleft()
            del self._line_byte_lengths[evicted.id]
            self._dropped_lines += 1
            self._bump_revision()
            self._notify(
                TextBufferChange(
                    TextBufferChangeKind.LINES_EVICTED,
                    evicted.id,
                    0,
                    1,
                )
            )
        line = TextLine(self._take_line_id())
        self._lines.append(line)
        self._line_byte_lengths[line.id] = 0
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
        self._next_line_id = self._next_counter(line_id, "text line id")
        return line_id

    def _bump_revision(self) -> None:
        self._revision = self._next_counter(
            self._revision, "text buffer revision"
        )

    @staticmethod
    def _next_counter(value: int, name: str) -> int:
        if value >= _MAX_UNSIGNED_64:
            raise OverflowError(f"{name} exhausted its unsigned 64-bit domain")
        return value + 1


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
        if not isinstance(self.text, str):
            raise TypeError("wrapped text row text must be a string")
        normalized = scalar_text(self.text)
        if normalized != self.text:
            object.__setattr__(self, "text", normalized)
        _bounded_nonnegative(
            self.grapheme_start, "wrapped row grapheme_start", _MAX_SIGNED_64
        )
        _bounded_nonnegative(
            self.grapheme_end, "wrapped row grapheme_end", _MAX_SIGNED_64
        )
        if self.grapheme_end < self.grapheme_start:
            raise ValueError("wrapped row grapheme range must be ordered")


@dataclass(frozen=True, slots=True)
class TextWrapCacheStats:
    hits: int = 0
    misses: int = 0
    line_invalidations: int = 0
    layout_invalidations: int = 0

    def __post_init__(self) -> None:
        _bounded_nonnegative(self.hits, "text wrap cache hits", _MAX_UNSIGNED_64)
        _bounded_nonnegative(
            self.misses, "text wrap cache misses", _MAX_UNSIGNED_64
        )
        _bounded_nonnegative(
            self.line_invalidations,
            "text wrap cache line_invalidations",
            _MAX_UNSIGNED_64,
        )
        _bounded_nonnegative(
            self.layout_invalidations,
            "text wrap cache layout_invalidations",
            _MAX_UNSIGNED_64,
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
            raise TypeError("text wrap layout must use a TextWrap value")
        if type(content_width) is not int or not -(2**31) <= content_width < 2**31:
            raise ValueError("text wrap content width must be a signed 32-bit integer")
        width = max(content_width, 0)
        if self._wrap is wrap and self._content_width == width:
            return
        self._wrap = wrap
        self._content_width = width
        self._entries.clear()
        self._layout_invalidations += 1

    def rows(self, line: TextLine, plain_text: str) -> tuple[WrappedTextRow, ...]:
        if not isinstance(line, TextLine):
            raise TypeError("text wrap cache requires a TextLine")
        if not isinstance(plain_text, str):
            raise TypeError("text wrap cache plain text must be a string")
        found = self._entries.get(line.id)
        if found is not None and found.revision == line.revision:
            self._hits += 1
            return found.rows
        self._misses += 1
        entry = _WrapEntry(line.revision, self._compute(scalar_text(plain_text)))
        self._entries[line.id] = entry
        return entry.rows

    def invalidate_line(self, line_id: int) -> None:
        _bounded_nonnegative(line_id, "text wrap cache line id", _MAX_UNSIGNED_64)
        if self._entries.pop(line_id, None) is not None:
            self._line_invalidations += 1

    def retain_lines(self, line_ids: Collection[int]) -> int:
        """Discard entries whose stable IDs are no longer retained."""

        if isinstance(line_ids, (str, bytes)):
            raise TypeError("text wrap retained line IDs must be a collection")
        retained: set[int] = set()
        for line_id in line_ids:
            _bounded_nonnegative(
                line_id, "text wrap cache retained line id", _MAX_UNSIGNED_64
            )
            retained.add(line_id)
        stale = tuple(line_id for line_id in self._entries if line_id not in retained)
        for line_id in stale:
            del self._entries[line_id]
        self._line_invalidations += len(stale)
        return len(stale)

    def clear(self) -> None:
        if self._entries:
            self._entries.clear()
            self._layout_invalidations += 1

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

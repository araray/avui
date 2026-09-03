"""Bounded, virtualized agent diff/patch review widget (AVUI-AGT-014)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any
import weakref

from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandRegistry,
    CommandResult,
    HandlerTier,
)
from avui.core import Point, Rect, Size, Visibility
from avui.errors import ArgumentError
from avui.layout import LayoutContext
from avui.render import Painter
from avui.text import grapheme_count, graphemes, sanitize
from avui.widget import (
    DataWidget,
    InvalidationClass,
    PresentationState,
    Property,
    PropertyDeclaration,
    PropertyError,
    WidgetConfig,
)

from .text_buffer import TextBuffer, TextBufferConfig, TextWrap
from .text_view import TextDecorationSpan, TextLineDecoration, TextView

DEFAULT_DIFF_MAX_HUNKS = 10_000
DEFAULT_DIFF_MAX_LINES = 100_000
DEFAULT_DIFF_MAX_BYTES = 16 * 1024 * 1024
DEFAULT_DIFF_MAX_LINE_BYTES = 64 * 1024
DEFAULT_DIFF_PROJECTION_HUNKS = 3
DEFAULT_DIFF_PROJECTION_LINES = 4_096
DEFAULT_DIFF_CONTEXT_LINES = 3

_MAX_HUNKS = 100_000
_MAX_LINES = 1_000_000
_MAX_BYTES = 256 * 1024 * 1024
_MAX_LINE_BYTES = 4 * 1024 * 1024
_MAX_PROJECTION_HUNKS = 25
_MAX_PROJECTION_LINES = 50_000
_MAX_CONTEXT_LINES = 1_000
_MAX_IDENTITY_BYTES = 4_096
_TRUNCATED_MARKER = "… [line truncated]"


class DiffViewMode(str, Enum):
    INLINE = "inline"
    SIDE_BY_SIDE = "side-by-side"


class DiffLineKind(str, Enum):
    CONTEXT = "context"
    ADDED = "added"
    REMOVED = "removed"
    METADATA = "metadata"
    FOLD = "fold"


@dataclass(frozen=True, slots=True)
class AgentDiffViewConfig:
    max_hunks: int = DEFAULT_DIFF_MAX_HUNKS
    max_lines: int = DEFAULT_DIFF_MAX_LINES
    max_total_bytes: int = DEFAULT_DIFF_MAX_BYTES
    max_line_bytes: int = DEFAULT_DIFF_MAX_LINE_BYTES
    projection_hunks: int = DEFAULT_DIFF_PROJECTION_HUNKS
    max_projection_lines: int = DEFAULT_DIFF_PROJECTION_LINES
    context_lines: int = DEFAULT_DIFF_CONTEXT_LINES

    def __post_init__(self) -> None:
        bounds = (
            ("max_hunks", self.max_hunks, 1, _MAX_HUNKS),
            ("max_lines", self.max_lines, 1, _MAX_LINES),
            ("max_total_bytes", self.max_total_bytes, self.max_line_bytes, _MAX_BYTES),
            (
                "max_line_bytes",
                self.max_line_bytes,
                len(_TRUNCATED_MARKER.encode("utf-8")),
                _MAX_LINE_BYTES,
            ),
            (
                "projection_hunks",
                self.projection_hunks,
                1,
                _MAX_PROJECTION_HUNKS,
            ),
            (
                "max_projection_lines",
                self.max_projection_lines,
                1,
                _MAX_PROJECTION_LINES,
            ),
            ("context_lines", self.context_lines, 0, _MAX_CONTEXT_LINES),
        )
        for name, value, minimum, maximum in bounds:
            if type(value) is not int or not minimum <= value <= maximum:
                raise ArgumentError(
                    f"agent-diff-view {name} must be in [{minimum}, {maximum}]",
                    parameter=name,
                    source="avui.widgets.AgentDiffViewConfig",
                    context={"minimum": minimum, "maximum": maximum},
                )


@dataclass(frozen=True, slots=True)
class DiffChangedSpan:
    start: int
    end: int


@dataclass(slots=True)
class DiffLine:
    kind: DiffLineKind
    text: str
    old_line: int | None = None
    new_line: int | None = None
    changed_span: DiffChangedSpan | None = None
    truncated: bool = False


@dataclass(slots=True)
class DiffHunk:
    identifier: int
    old_path: str
    new_path: str
    header: str
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: list[DiffLine] = field(default_factory=list)


def _bounded_text(value: str, maximum: int) -> tuple[str, bool]:
    safe = sanitize(value)
    if len(safe.encode("utf-8")) <= maximum:
        return safe, False
    allowed = max(0, maximum - len(_TRUNCATED_MARKER.encode("utf-8")))
    output: list[str] = []
    used = 0
    for cluster in graphemes(safe):
        width = len(cluster.encode("utf-8"))
        if used + width > allowed:
            break
        output.append(cluster)
        used += width
    return "".join(output) + _TRUNCATED_MARKER, True


def _source_lines(source: str) -> Iterator[str]:
    """Yield caller-owned source one line at a time without a split list."""
    offset = 0
    while offset <= len(source):
        newline = source.find("\n", offset)
        if newline < 0:
            yield source[offset:].removesuffix("\r")
            break
        yield source[offset:newline].removesuffix("\r")
        offset = newline + 1


def _parse_range(value: str, cursor: int) -> tuple[int, int, int] | None:
    begin = cursor
    while cursor < len(value) and value[cursor].isdigit():
        cursor += 1
    if begin == cursor:
        return None
    start = int(value[begin:cursor])
    count = 1
    if cursor < len(value) and value[cursor] == ",":
        cursor += 1
        begin = cursor
        while cursor < len(value) and value[cursor].isdigit():
            cursor += 1
        if begin == cursor:
            return None
        count = int(value[begin:cursor])
    return start, count, cursor


def _parse_hunk_header(value: str) -> tuple[int, int, int, int] | None:
    if not value.startswith("@@ -"):
        return None
    old = _parse_range(value, 4)
    if old is None or old[2] + 2 > len(value) or value[old[2] : old[2] + 2] != " +":
        return None
    new = _parse_range(value, old[2] + 2)
    if new is None or value[new[2] : new[2] + 3] != " @@":
        return None
    return old[0], old[1], new[0], new[1]


def _changed_pair(old: str, new: str) -> tuple[DiffChangedSpan, DiffChangedSpan]:
    old_clusters, new_clusters = graphemes(old), graphemes(new)
    prefix = 0
    while (
        prefix < len(old_clusters)
        and prefix < len(new_clusters)
        and old_clusters[prefix] == new_clusters[prefix]
    ):
        prefix += 1
    suffix = 0
    while (
        prefix + suffix < len(old_clusters)
        and prefix + suffix < len(new_clusters)
        and old_clusters[-suffix - 1] == new_clusters[-suffix - 1]
    ):
        suffix += 1
    return (
        DiffChangedSpan(prefix, len(old_clusters) - suffix),
        DiffChangedSpan(prefix, len(new_clusters) - suffix),
    )


class AgentDiffModel:
    """One-pass bounded unified-diff representation."""

    def __init__(self, config: AgentDiffViewConfig | None = None) -> None:
        self._config = config or AgentDiffViewConfig()
        if not isinstance(self._config, AgentDiffViewConfig):
            raise ArgumentError(
                "agent diff model config must be typed",
                parameter="config",
                source="avui.widgets.AgentDiffModel.__init__",
            )
        self._hunks: list[DiffHunk] = []
        self._retained_lines = 0
        self._retained_bytes = 0
        self._total_hunks = 0
        self._dropped_hunks = 0
        self._dropped_lines = 0
        self._truncated_lines = 0
        self._truncated = False
        self._revision = 0
        self._diff_id = ""
        self._trace_id = ""
        self._next_hunk_id = 1
        self._next_observer = 1
        self._observers: dict[int, Callable[[], None]] = {}

    @property
    def config(self) -> AgentDiffViewConfig:
        return self._config

    @property
    def hunks(self) -> tuple[DiffHunk, ...]:
        return tuple(self._hunks)

    def hunk(self, index: int) -> DiffHunk | None:
        return self._hunks[index] if 0 <= index < len(self._hunks) else None

    @property
    def retained_hunks(self) -> int:
        return len(self._hunks)

    @property
    def total_hunks(self) -> int:
        return self._total_hunks

    @property
    def retained_lines(self) -> int:
        return self._retained_lines

    @property
    def retained_bytes(self) -> int:
        return self._retained_bytes

    @property
    def dropped_hunks(self) -> int:
        return self._dropped_hunks

    @property
    def dropped_lines(self) -> int:
        return self._dropped_lines

    @property
    def truncated_lines(self) -> int:
        return self._truncated_lines

    @property
    def truncated(self) -> bool:
        return self._truncated

    @property
    def revision(self) -> int:
        return self._revision

    @property
    def diff_id(self) -> str:
        return self._diff_id

    @property
    def trace_id(self) -> str:
        return self._trace_id

    def _can_retain(self, byte_count: int) -> bool:
        return (
            self._retained_lines < self._config.max_lines
            and self._retained_bytes + byte_count <= self._config.max_total_bytes
        )

    @staticmethod
    def _compute_changed_spans(hunk: DiffHunk) -> None:
        cursor = 0
        while cursor < len(hunk.lines):
            if hunk.lines[cursor].kind is not DiffLineKind.REMOVED:
                cursor += 1
                continue
            removed_begin = cursor
            while cursor < len(hunk.lines) and hunk.lines[cursor].kind is DiffLineKind.REMOVED:
                cursor += 1
            added_begin = cursor
            while cursor < len(hunk.lines) and hunk.lines[cursor].kind is DiffLineKind.ADDED:
                cursor += 1
            for offset in range(min(added_begin - removed_begin, cursor - added_begin)):
                old_span, new_span = _changed_pair(
                    hunk.lines[removed_begin + offset].text,
                    hunk.lines[added_begin + offset].text,
                )
                if old_span.start < old_span.end:
                    hunk.lines[removed_begin + offset].changed_span = old_span
                if new_span.start < new_span.end:
                    hunk.lines[added_begin + offset].changed_span = new_span

    def load_unified(self, source: str, diff_id: str, trace_id: str) -> None:
        for name, value in (("source", source), ("diff_id", diff_id), ("trace_id", trace_id)):
            if not isinstance(value, str):
                raise ArgumentError(
                    "agent diff input and identities must be strings",
                    parameter=name,
                    source="avui.widgets.AgentDiffModel.load_unified",
                )
        diff_id, trace_id = sanitize(diff_id), sanitize(trace_id)
        for name, value in (("diff_id", diff_id), ("trace_id", trace_id)):
            if (
                not value
                or len(value.encode("utf-8")) > _MAX_IDENTITY_BYTES
                or "\n" in value
            ):
                raise ArgumentError(
                    "agent-diff-view requires one-line diff and trace IDs of "
                    "at most 4096 bytes",
                    parameter=name,
                    source="avui.widgets.AgentDiffModel.load_unified",
                    context={"maximum": _MAX_IDENTITY_BYTES},
                )
        self._hunks.clear()
        self._retained_lines = self._retained_bytes = 0
        self._total_hunks = self._dropped_hunks = self._dropped_lines = 0
        self._truncated_lines = 0
        self._truncated = False
        self._next_hunk_id = 1
        self._diff_id, self._trace_id = diff_id, trace_id
        old_path = new_path = ""
        current: DiffHunk | None = None
        old_line = new_line = 0
        old_remaining = new_remaining = 0
        saw_hunk = False

        for line in _source_lines(source):
            if (
                current is not None
                and old_remaining == 0
                and new_remaining == 0
                and not line.startswith("\\ No newline")
            ):
                current = None
            if current is None and line.startswith("--- "):
                old_path, path_truncated = _bounded_text(
                    line[4:].split("\t", 1)[0], self._config.max_line_bytes
                )
                if path_truncated:
                    self._truncated_lines += 1
                    self._truncated = True
                continue
            if current is None and line.startswith("+++ "):
                new_path, path_truncated = _bounded_text(
                    line[4:].split("\t", 1)[0], self._config.max_line_bytes
                )
                if path_truncated:
                    self._truncated_lines += 1
                    self._truncated = True
                continue
            header = _parse_hunk_header(line)
            if header is not None:
                saw_hunk = True
                self._total_hunks += 1
                old_line, old_remaining, new_line, new_remaining = header
                safe_header, header_truncated = _bounded_text(
                    line, self._config.max_line_bytes
                )
                hunk_bytes = sum(
                    len(value.encode("utf-8"))
                    for value in (safe_header, old_path, new_path)
                )
                if (
                    len(self._hunks) >= self._config.max_hunks
                    or not self._can_retain(hunk_bytes)
                ):
                    self._dropped_hunks += 1
                    self._truncated = True
                    current = None
                    continue
                current = DiffHunk(
                    self._next_hunk_id,
                    old_path,
                    new_path,
                    safe_header,
                    *header,
                )
                self._next_hunk_id += 1
                self._hunks.append(current)
                self._retained_bytes += hunk_bytes
                if header_truncated:
                    self._truncated_lines += 1
                    self._truncated = True
                continue
            if current is None:
                if saw_hunk and line and not line.startswith("\\"):
                    self._dropped_lines += 1
                    self._truncated = True
                continue
            if line.startswith("+"):
                selected = DiffLine(DiffLineKind.ADDED, line[1:], new_line=new_line)
                new_line += 1
                new_remaining = max(0, new_remaining - 1)
            elif line.startswith("-"):
                selected = DiffLine(DiffLineKind.REMOVED, line[1:], old_line=old_line)
                old_line += 1
                old_remaining = max(0, old_remaining - 1)
            elif line.startswith(" "):
                selected = DiffLine(
                    DiffLineKind.CONTEXT, line[1:], old_line, new_line
                )
                old_line += 1
                new_line += 1
                old_remaining = max(0, old_remaining - 1)
                new_remaining = max(0, new_remaining - 1)
            elif line.startswith("\\ No newline"):
                selected = DiffLine(DiffLineKind.METADATA, line[1:])
            else:
                current = None
                continue
            selected.text, selected.truncated = _bounded_text(
                selected.text, self._config.max_line_bytes
            )
            byte_count = len(selected.text.encode("utf-8"))
            if not self._can_retain(byte_count):
                self._dropped_lines += 1
                self._truncated = True
                continue
            current.lines.append(selected)
            self._retained_lines += 1
            self._retained_bytes += byte_count
            if selected.truncated:
                self._truncated_lines += 1
                self._truncated = True

        for hunk in self._hunks:
            self._compute_changed_spans(hunk)
        self._changed()

    def clear(self) -> None:
        self._hunks.clear()
        self._retained_lines = self._retained_bytes = 0
        self._total_hunks = self._dropped_hunks = self._dropped_lines = 0
        self._truncated_lines = 0
        self._truncated = False
        self._diff_id = self._trace_id = ""
        self._changed()

    @property
    def export_unified(self) -> str:
        rows: list[str] = []
        previous = ("", "")
        marker = {
            DiffLineKind.ADDED: "+",
            DiffLineKind.REMOVED: "-",
            DiffLineKind.CONTEXT: " ",
            DiffLineKind.METADATA: "\\",
            DiffLineKind.FOLD: "…",
        }
        for hunk in self._hunks:
            paths = (hunk.old_path, hunk.new_path)
            if paths != previous:
                rows.extend((f"--- {hunk.old_path}", f"+++ {hunk.new_path}"))
                previous = paths
            rows.append(hunk.header)
            rows.extend(marker[line.kind] + line.text for line in hunk.lines)
        return "\n".join(rows) + ("\n" if rows else "")

    def add_observer(self, observer: Callable[[], None]) -> int:
        if not callable(observer):
            raise ArgumentError(
                "agent diff observer must be callable",
                parameter="observer",
                source="avui.widgets.AgentDiffModel.add_observer",
            )
        identifier = self._next_observer
        self._next_observer += 1
        self._observers[identifier] = observer
        return identifier

    def remove_observer(self, identifier: int) -> bool:
        return self._observers.pop(identifier, None) is not None

    def _changed(self) -> None:
        self._revision += 1
        for observer in tuple(self._observers.values()):
            observer()

    def inspect(self) -> dict[str, object]:
        return {
            "diff_id": self._diff_id,
            "trace_id": self._trace_id,
            "revision": self._revision,
            "total_hunks": self._total_hunks,
            "retained_hunks": len(self._hunks),
            "retained_lines": self._retained_lines,
            "retained_bytes": self._retained_bytes,
            "dropped_hunks": self._dropped_hunks,
            "dropped_lines": self._dropped_lines,
            "truncated_lines": self._truncated_lines,
            "truncated": self._truncated,
            "hunks": [
                {
                    "id": hunk.identifier,
                    "old_path": hunk.old_path,
                    "new_path": hunk.new_path,
                    "header": hunk.header,
                    "old_start": hunk.old_start,
                    "old_count": hunk.old_count,
                    "new_start": hunk.new_start,
                    "new_count": hunk.new_count,
                    "retained_lines": len(hunk.lines),
                }
                for hunk in self._hunks
            ],
        }


@dataclass(frozen=True, slots=True)
class DiffReviewRequest:
    diff_id: str
    trace_id: str
    preview: str
    hunk_count: int


class DiffReviewActionService(ABC):
    """Host-owned capability, approval-overlay, and mutation route."""

    @abstractmethod
    def can_apply(self, request: DiffReviewRequest, context: CommandContext) -> bool: ...

    @abstractmethod
    def can_reject(self, request: DiffReviewRequest, context: CommandContext) -> bool: ...

    @abstractmethod
    def request_apply_approval(
        self, request: DiffReviewRequest, context: CommandContext
    ) -> CommandResult: ...

    @abstractmethod
    def request_reject_approval(
        self, request: DiffReviewRequest, context: CommandContext
    ) -> CommandResult: ...


@dataclass(frozen=True, slots=True)
class _ProjectedLine:
    text: str
    line_class: str
    spans: tuple[TextDecorationSpan, ...] = ()


class _DiffPane(TextView):
    """Inert projection pane; the parent owns every scroll operation."""

    def on_mount(self) -> None:
        return None

    def on_unmount(self) -> None:
        return None


def _child_config(config: WidgetConfig, suffix: str, role: str) -> WidgetConfig:
    return WidgetConfig(
        f"{config.id}.{suffix}",
        type_name="TextView",
        style_role=role,
        tags=config.tags,
        focusable=False,
    )


def _numbered(number: int | None, text: str) -> str:
    return f"{number if number is not None else '':>6} │ {text}"


class AgentDiffView(DataWidget):
    def __init__(
        self,
        config: WidgetConfig,
        model: AgentDiffModel | None = None,
        model_config: AgentDiffViewConfig | None = None,
    ) -> None:
        selected = WidgetConfig(
            config.id,
            type_name="AgentDiffView",
            style_role="agent-diff-view",
            tags=config.tags,
            focusable=True,
        )
        super().__init__(selected)
        self._owned_model = model is None
        self.model = model or AgentDiffModel(model_config)
        if not isinstance(self.model, AgentDiffModel):
            raise ArgumentError(
                "agent diff view model must be typed",
                parameter="model",
                source="avui.widgets.AgentDiffView.__init__",
            )
        projection = TextBufferConfig(
            self.model.config.max_projection_lines,
            self.model.config.max_line_bytes + 128,
        )
        self.inline_view = _DiffPane(
            _child_config(config, "inline", "agent-diff-inline"),
            TextBuffer(projection),
        )
        self.old_view = _DiffPane(
            _child_config(config, "old", "agent-diff-old"), TextBuffer(projection)
        )
        self.new_view = _DiffPane(
            _child_config(config, "new", "agent-diff-new"), TextBuffer(projection)
        )
        for view in (self.inline_view, self.old_view, self.new_view):
            view.set_wrap(TextWrap.NONE)
            view.set_selectable(True)
            self.add_child(view)
        self.old_view.set_visibility(Visibility.HIDDEN)
        self.new_view.set_visibility(Visibility.HIDDEN)
        self._mode = Property(
            self.properties,
            "mode",
            PropertyDeclaration(
                str,
                DiffViewMode.INLINE.value,
                normalize=self._normalize_mode,
                invalidation=InvalidationClass.MEASURE,
                config_eligible=True,
            ),
        )
        self._mode.add_observer(lambda _old, _new: self._rebuild_projection())
        self._current_hunk = 0
        self._materialized_hunks = 0
        self._materialized_rows = 0
        self._observer = self.model.add_observer(self._model_changed)
        self._commands: CommandRegistry | None = None
        self._actions: DiffReviewActionService | None = None
        self._handlers: list[int] = []
        self._rebuild_projection()

    @staticmethod
    def _normalize_mode(value: str) -> str:
        try:
            DiffViewMode(value)
        except ValueError as error:
            raise PropertyError(
                "agent-diff-view.mode: expected inline or side-by-side"
            ) from error
        return value

    @property
    def mode(self) -> DiffViewMode:
        return DiffViewMode(self._mode.get())

    def set_mode(self, mode: DiffViewMode) -> bool:
        if not isinstance(mode, DiffViewMode):
            raise self._public_argument_failure(
                "set_mode", "mode", "agent diff mode must be typed"
            )
        return self._mode.set(mode.value)

    @property
    def current_hunk_index(self) -> int:
        return self._current_hunk

    @property
    def materialized_hunks(self) -> int:
        return self._materialized_hunks

    @property
    def materialized_rows(self) -> int:
        return self._materialized_rows

    def _model_changed(self) -> None:
        if self._current_hunk >= self.model.retained_hunks:
            self._current_hunk = max(0, self.model.retained_hunks - 1)
        self._rebuild_projection()

    def select_hunk(self, index: int) -> bool:
        if type(index) is not int:
            raise self._public_argument_failure(
                "select_hunk", "index", "diff hunk index must be an integer"
            )
        if not 0 <= index < self.model.retained_hunks or index == self._current_hunk:
            return False
        self._current_hunk = index
        self._rebuild_projection()
        self.mark_invalidated(InvalidationClass.SEMANTICS)
        return True

    def next_hunk(self) -> bool:
        return self.select_hunk(self._current_hunk + 1)

    def previous_hunk(self) -> bool:
        return self.select_hunk(self._current_hunk - 1)

    def scroll_rows(self, delta: int) -> bool:
        if self.mode is DiffViewMode.INLINE:
            return self.inline_view.scroll_rows(delta)
        old_moved = self.old_view.scroll_rows(delta)
        new_moved = self.new_view.scroll_rows(delta)
        return old_moved or new_moved

    def scroll_pages(self, pages: int) -> bool:
        if self.mode is DiffViewMode.INLINE:
            return self.inline_view.scroll_pages(pages)
        old_moved = self.old_view.scroll_pages(pages)
        new_moved = self.new_view.scroll_pages(pages)
        return old_moved or new_moved

    @staticmethod
    def _folded_lines(
        hunk: DiffHunk, context_lines: int, max_output: int
    ) -> list[DiffLine]:
        output: list[DiffLine] = []
        cursor = 0
        while cursor < len(hunk.lines) and len(output) < max_output:
            if hunk.lines[cursor].kind is not DiffLineKind.CONTEXT:
                output.append(hunk.lines[cursor])
                cursor += 1
                continue
            begin = cursor
            while cursor < len(hunk.lines) and hunk.lines[cursor].kind is DiffLineKind.CONTEXT:
                cursor += 1
            count = cursor - begin
            if count <= context_lines * 2 + 1:
                output.extend(
                    hunk.lines[begin : begin + min(count, max_output - len(output))]
                )
            else:
                leading = min(context_lines, max_output - len(output))
                output.extend(hunk.lines[begin : begin + leading])
                if len(output) >= max_output:
                    break
                output.append(
                    DiffLine(
                        DiffLineKind.FOLD,
                        f"{count - context_lines * 2} unchanged lines folded",
                    )
                )
                trailing = min(context_lines, max_output - len(output))
                output.extend(hunk.lines[cursor - trailing : cursor])
        return output

    @staticmethod
    def _assign_projection(view: TextView, rows: Sequence[_ProjectedLine]) -> None:
        view.set_text("\n".join(row.text for row in rows))
        view.set_line_decorations(
            tuple(
                TextLineDecoration(
                    view.buffer.line(index).id, row.line_class, row.spans
                )
                for index, row in enumerate(rows)
                if index < view.buffer.size
            )
        )

    def _inline_projection(self, hunks: Sequence[DiffHunk]) -> None:
        maximum = self.model.config.max_projection_lines
        rows: list[_ProjectedLine] = [
            _ProjectedLine(
                f"hunk {self._current_hunk + 1}/{self.model.total_hunks}", "position"
            )
        ]
        current = self.model.hunk(self._current_hunk)
        for hunk in hunks:
            if len(rows) >= maximum:
                break
            rows.append(_ProjectedLine(f"{hunk.old_path} → {hunk.new_path}", "file"))
            if len(rows) >= maximum:
                break
            rows.append(
                _ProjectedLine(
                    hunk.header,
                    "hunk-current" if hunk is current else "hunk",
                )
            )
            for line in self._folded_lines(
                hunk, self.model.config.context_lines, maximum - len(rows)
            ):
                if len(rows) >= maximum:
                    break
                marker = {
                    DiffLineKind.ADDED: "+",
                    DiffLineKind.REMOVED: "-",
                    DiffLineKind.CONTEXT: " ",
                    DiffLineKind.METADATA: "\\",
                    DiffLineKind.FOLD: "…",
                }[line.kind]
                prefix = _numbered(line.old_line, marker) + " "
                spans = (
                    (
                        TextDecorationSpan(
                            grapheme_count(prefix) + line.changed_span.start,
                            grapheme_count(prefix) + line.changed_span.end,
                            "changed",
                        ),
                    )
                    if line.changed_span is not None
                    else ()
                )
                rows.append(_ProjectedLine(prefix + line.text, line.kind.value, spans))
        if len(rows) == maximum:
            rows[-1] = _ProjectedLine("… projection clipped", "truncated")
        self._materialized_rows = len(rows)
        self._assign_projection(self.inline_view, rows)

    def _side_projection(self, hunks: Sequence[DiffHunk]) -> None:
        maximum = self.model.config.max_projection_lines
        position = f"hunk {self._current_hunk + 1}/{self.model.total_hunks}"
        old_rows = [_ProjectedLine(position, "position")]
        new_rows = [_ProjectedLine(position, "position")]
        current = self.model.hunk(self._current_hunk)

        def push(old: _ProjectedLine, new: _ProjectedLine) -> bool:
            if len(old_rows) >= maximum:
                return False
            old_rows.append(old)
            new_rows.append(new)
            return True

        for hunk in hunks:
            hunk_class = "hunk-current" if hunk is current else "hunk"
            if not push(
                _ProjectedLine(hunk.old_path, "file"),
                _ProjectedLine(hunk.new_path, "file"),
            ) or not push(
                _ProjectedLine(hunk.header, hunk_class),
                _ProjectedLine(hunk.header, hunk_class),
            ):
                break
            lines = self._folded_lines(
                hunk, self.model.config.context_lines, maximum - len(old_rows)
            )
            cursor = 0
            while cursor < len(lines) and len(old_rows) < maximum:
                if lines[cursor].kind is not DiffLineKind.REMOVED:
                    line = lines[cursor]
                    cursor += 1
                    push(
                        _ProjectedLine(
                            _numbered(
                                line.old_line,
                                "" if line.kind is DiffLineKind.ADDED else line.text,
                            ),
                            "empty" if line.kind is DiffLineKind.ADDED else line.kind.value,
                        ),
                        _ProjectedLine(
                            _numbered(
                                line.new_line,
                                "" if line.kind is DiffLineKind.REMOVED else line.text,
                            ),
                            "empty" if line.kind is DiffLineKind.REMOVED else line.kind.value,
                        ),
                    )
                    continue
                removed_begin = cursor
                while cursor < len(lines) and lines[cursor].kind is DiffLineKind.REMOVED:
                    cursor += 1
                added_begin = cursor
                while cursor < len(lines) and lines[cursor].kind is DiffLineKind.ADDED:
                    cursor += 1
                count = max(added_begin - removed_begin, cursor - added_begin)
                for offset in range(count):
                    removed = (
                        lines[removed_begin + offset]
                        if removed_begin + offset < added_begin
                        else None
                    )
                    added = (
                        lines[added_begin + offset]
                        if added_begin + offset < cursor
                        else None
                    )
                    old_prefix = _numbered(removed.old_line if removed else None, "")
                    new_prefix = _numbered(added.new_line if added else None, "")
                    old_spans = (
                        (
                            TextDecorationSpan(
                                grapheme_count(old_prefix) + removed.changed_span.start,
                                grapheme_count(old_prefix) + removed.changed_span.end,
                                "changed",
                            ),
                        )
                        if removed is not None and removed.changed_span is not None
                        else ()
                    )
                    new_spans = (
                        (
                            TextDecorationSpan(
                                grapheme_count(new_prefix) + added.changed_span.start,
                                grapheme_count(new_prefix) + added.changed_span.end,
                                "changed",
                            ),
                        )
                        if added is not None and added.changed_span is not None
                        else ()
                    )
                    if not push(
                        _ProjectedLine(
                            old_prefix + (removed.text if removed else ""),
                            "removed" if removed else "empty",
                            old_spans,
                        ),
                        _ProjectedLine(
                            new_prefix + (added.text if added else ""),
                            "added" if added else "empty",
                            new_spans,
                        ),
                    ):
                        break
        if len(old_rows) == maximum:
            old_rows[-1] = _ProjectedLine("… projection clipped", "truncated")
            new_rows[-1] = _ProjectedLine("… projection clipped", "truncated")
        self._materialized_rows = len(old_rows)
        self._assign_projection(self.old_view, old_rows)
        self._assign_projection(self.new_view, new_rows)

    def _rebuild_projection(self) -> None:
        if self.model.retained_hunks == 0:
            self._materialized_hunks = self._materialized_rows = 0
            empty = (_ProjectedLine("No diff hunks", "empty"),)
            for view in (self.inline_view, self.old_view, self.new_view):
                self._assign_projection(view, empty)
            self.set_presentation_state(PresentationState.EMPTY, "No diff hunks")
        else:
            if self.presentation_state is PresentationState.EMPTY:
                self.set_presentation_state(PresentationState.NORMAL)
            wanted = min(
                self.model.config.projection_hunks, self.model.retained_hunks
            )
            begin = max(0, self._current_hunk - wanted // 2)
            begin = min(begin, self.model.retained_hunks - wanted)
            hunks = tuple(
                selected
                for index in range(begin, begin + wanted)
                if (selected := self.model.hunk(index)) is not None
            )
            self._materialized_hunks = len(hunks)
            if self.mode is DiffViewMode.INLINE:
                self._inline_projection(hunks)
            else:
                self._side_projection(hunks)
        inline = self.mode is DiffViewMode.INLINE
        self.inline_view.set_visibility(
            Visibility.VISIBLE if inline else Visibility.HIDDEN
        )
        self.old_view.set_visibility(
            Visibility.HIDDEN if inline else Visibility.VISIBLE
        )
        self.new_view.set_visibility(
            Visibility.HIDDEN if inline else Visibility.VISIBLE
        )
        self.mark_invalidated(InvalidationClass.MEASURE)

    def _request(self) -> DiffReviewRequest:
        return DiffReviewRequest(
            self.model.diff_id,
            self.model.trace_id,
            self.model.export_unified,
            self.model.total_hunks,
        )

    def _act(self, apply: bool, context: CommandContext) -> CommandResult:
        if self._actions is None or self.model.retained_hunks == 0:
            return CommandResult.failed(
                "agent-diff-view: diff or host approval action service unavailable"
            )
        if apply and self.model.truncated:
            return CommandResult.failed(
                "agent-diff-view: truncated diffs cannot be applied"
            )
        request = self._request()
        enabled = (
            self._actions.can_apply(request, context)
            if apply
            else self._actions.can_reject(request, context)
        )
        if not enabled:
            return CommandResult.failed(
                "agent-diff-view: capability or approval unavailable"
            )
        return (
            self._actions.request_apply_approval(request, context)
            if apply
            else self._actions.request_reject_approval(request, context)
        )

    def _register_commands(self) -> None:
        commands = self._commands
        if commands is None:
            return
        for identifier, title, schema in (
            ("diff.hunk.next", "Select next diff hunk", ()),
            ("diff.hunk.previous", "Select previous diff hunk", ()),
            ("diff.mode.toggle", "Toggle diff layout mode", ()),
            (
                "diff.scroll.line",
                "Scroll diff by lines",
                (ArgField("delta", ArgKind.INTEGER),),
            ),
            (
                "diff.scroll.page",
                "Scroll diff by pages",
                (ArgField("pages", ArgKind.INTEGER),),
            ),
            ("diff.apply", "Apply diff through approval", ()),
            ("diff.reject", "Reject diff through approval", ()),
        ):
            if not commands.is_registered(identifier):
                commands.register_command(identifier, title, schema)
        owner = weakref.ref(self)

        def add(
            identifier: str,
            handler: Callable[[AgentDiffView, CommandContext], CommandResult],
            enabled: Callable[[AgentDiffView, CommandContext], bool] | None = None,
        ) -> None:
            def run(context: CommandContext) -> CommandResult:
                selected = owner()
                return (
                    CommandResult.failed("agent diff view destroyed")
                    if selected is None
                    else handler(selected, context)
                )

            def can_run(context: CommandContext) -> bool:
                selected = owner()
                return selected is not None and (
                    enabled is None or enabled(selected, context)
                )

            self._handlers.append(
                commands.add_handler(
                    identifier, HandlerTier.WIDGET_LOCAL, self.identifier, can_run, run
                )
            )

        add(
            "diff.hunk.next",
            lambda selected, _ctx: CommandResult.completed()
            if selected.next_hunk()
            else CommandResult.failed("no next diff hunk"),
        )
        add(
            "diff.hunk.previous",
            lambda selected, _ctx: CommandResult.completed()
            if selected.previous_hunk()
            else CommandResult.failed("no previous diff hunk"),
        )
        add("diff.mode.toggle", lambda selected, _ctx: selected._toggle_mode())
        add("diff.scroll.line", lambda selected, ctx: selected._scroll(ctx, False))
        add("diff.scroll.page", lambda selected, ctx: selected._scroll(ctx, True))
        add(
            "diff.apply",
            lambda selected, ctx: selected._act(True, ctx),
            lambda selected, ctx: (
                selected._actions is not None
                and selected.model.retained_hunks > 0
                and not selected.model.truncated
                and selected._actions.can_apply(selected._request(), ctx)
            ),
        )
        add(
            "diff.reject",
            lambda selected, ctx: selected._act(False, ctx),
            lambda selected, ctx: (
                selected._actions is not None
                and selected.model.retained_hunks > 0
                and selected._actions.can_reject(selected._request(), ctx)
            ),
        )

    def _toggle_mode(self) -> CommandResult:
        self.set_mode(
            DiffViewMode.SIDE_BY_SIDE
            if self.mode is DiffViewMode.INLINE
            else DiffViewMode.INLINE
        )
        return CommandResult.completed({"mode": self.mode.value})

    def _scroll(self, context: CommandContext, page: bool) -> CommandResult:
        name = "pages" if page else "delta"
        raw = context.args.get(name, 1)
        value = raw if type(raw) is int else 1
        moved = self.scroll_pages(value) if page else self.scroll_rows(value)
        return (
            CommandResult.completed()
            if moved
            else CommandResult.failed("diff cannot scroll further")
        )

    def on_measure(self, context: LayoutContext, available: Size) -> Size:
        return available

    def on_arrange(self, context: LayoutContext, content: Rect) -> None:
        if self.mode is DiffViewMode.INLINE:
            self.inline_view.arrange(content)
            return
        old_width = content.size.width // 2
        self.old_view.arrange(
            Rect(content.origin, Size(old_width, content.size.height))
        )
        self.new_view.arrange(
            Rect(
                Point(content.origin.x + old_width, content.origin.y),
                Size(content.size.width - old_width, content.size.height),
            )
        )

    def paint_content(self, painter: Painter) -> None:
        return None

    def paint_children(self, painter: Painter) -> None:
        if self.presentation_state is PresentationState.NORMAL:
            super().paint_children(painter)

    def on_mount(self) -> None:
        if self.tree is None:
            return
        self._commands = self.tree.command_registry
        self._actions = self.tree.diff_review_action_service
        self._register_commands()

    def on_unmount(self) -> None:
        commands, self._commands = self._commands, None
        handlers = tuple(self._handlers)
        self._handlers.clear()
        self._actions = None
        errors: list[BaseException] = []
        if commands is not None:
            for handler in handlers:
                try:
                    commands.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        try:
            super().on_unmount()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("agent diff view unmount failed", errors)

    def on_dispose(self) -> None:
        observer, self._observer = self._observer, 0
        try:
            if observer:
                self.model.remove_observer(observer)
        finally:
            super().on_dispose()

    @property
    def style_parts(self) -> Sequence[str]:
        return (
            "inline",
            "old",
            "new",
            "position",
            "file",
            "hunk",
            "hunk-current",
            "context",
            "added",
            "removed",
            "metadata",
            "fold",
            "empty",
            "truncated",
            "changed",
        )

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        position = (
            f"hunk {self._current_hunk + 1}/{self.model.total_hunks}"
            if self.model.retained_hunks
            else "hunk 0/0"
        )
        output.update(
            {
                "model": self.model.inspect(),
                "diff_view": {
                    "mode": self.mode.value,
                    "current_hunk": self._current_hunk + 1
                    if self.model.retained_hunks
                    else None,
                    "hunk_position": position,
                    "materialized_hunks": self._materialized_hunks,
                    "materialized_rows": self._materialized_rows,
                    "projection_hunk_limit": self.model.config.projection_hunks,
                    "projection_row_limit": self.model.config.max_projection_lines,
                    "actions_available": self._actions is not None,
                    "filesystem_read_only": True,
                },
                "accessibility": {
                    "role": "document",
                    "label": "Diff review",
                    "read_only": True,
                    "description": position,
                },
            }
        )
        return output


__all__ = [
    "AgentDiffModel",
    "AgentDiffView",
    "AgentDiffViewConfig",
    "DiffChangedSpan",
    "DiffHunk",
    "DiffLine",
    "DiffLineKind",
    "DiffReviewActionService",
    "DiffReviewRequest",
    "DiffViewMode",
]

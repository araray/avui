"""Bounded agent transcript model, stream bridge, and widget (AVUI-AGT-003/005)."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import Enum
from typing import Any
import weakref

from avui.control import AuditEntry, INTERNAL_AUDIT_IDENTITY
from avui.commands import (
    ArgField,
    ArgKind,
    CommandContext,
    CommandResult,
    HandlerTier,
)
from avui.data import (
    StreamSequencer,
    StreamSequencerConfig,
    TokenStreamAdapter,
    is_gap_marker,
    streaming_buffer,
)
from avui.errors import ArgumentError
from avui.render import Style
from avui.text import grapheme_count, graphemes, sanitize
from avui.widget import (
    InvalidationClass,
    PersistenceField,
    Property,
    PropertyDeclaration,
    PropertyError,
    Sensitivity,
    WidgetConfig,
    WidgetError,
)

from .text_buffer import TextBuffer, TextBufferConfig, TextBufferPoint
from .text_view import TextView

DEFAULT_TRANSCRIPT_BLOCKS = 10_000
DEFAULT_TRANSCRIPT_BLOCK_BYTES = 256 * 1024
DEFAULT_TRANSCRIPT_TOTAL_BYTES = 16 * 1024 * 1024
DEFAULT_TRANSCRIPT_TOTAL_LINES = 100_000
_MAX_TRANSCRIPT_BLOCKS = 100_000
_MAX_TRANSCRIPT_BYTES = 256 * 1024 * 1024
_MAX_TRANSCRIPT_LINES = 1_000_000
_MAX_METADATA_BYTES = 4096
_MAX_UINT64 = 2**64 - 1
_TRUNCATED_MARKER = " … [block truncated]"


def _transcript_argument(
    message: str,
    parameter: str,
    source: str,
    *,
    context: Mapping[str, object] | None = None,
) -> ArgumentError:
    return ArgumentError(
        message,
        parameter=parameter,
        context=context,
        source=source,
    )


class TranscriptRole(str, Enum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"
    TOOL = "tool"


class TranscriptStatus(str, Enum):
    PENDING = "PENDING"
    STREAMING = "STREAMING"
    COMPLETE = "COMPLETE"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    INTERRUPTED_GAP = "INTERRUPTED-GAP"


class TranscriptTimestampMode(str, Enum):
    ABSOLUTE = "absolute"
    RELATIVE = "relative"


class SpeakerKind(str, Enum):
    OWNER = "owner"
    PERSONA = "persona"
    DELEGATED = "delegated"
    TOOL = "tool"


_SPEAKER_KIND_MARKERS = {
    SpeakerKind.OWNER: "[*]",
    SpeakerKind.PERSONA: "[p]",
    SpeakerKind.DELEGATED: "[d]",
    SpeakerKind.TOOL: "[t]",
}


def speaker_kind_marker(kind: SpeakerKind) -> str:
    if not isinstance(kind, SpeakerKind):
        raise _transcript_argument(
            "speaker kind marker requires SpeakerKind",
            "kind",
            "avui.widgets.speaker_kind_marker",
        )
    return _SPEAKER_KIND_MARKERS[kind]


@dataclass(frozen=True, slots=True)
class AgentTranscriptConfig:
    capacity: int = DEFAULT_TRANSCRIPT_BLOCKS
    max_block_bytes: int = DEFAULT_TRANSCRIPT_BLOCK_BYTES
    max_total_bytes: int = DEFAULT_TRANSCRIPT_TOTAL_BYTES
    max_total_lines: int = DEFAULT_TRANSCRIPT_TOTAL_LINES
    persist_content: bool = False

    def __post_init__(self) -> None:
        for name in (
            "capacity",
            "max_block_bytes",
            "max_total_bytes",
            "max_total_lines",
        ):
            if type(getattr(self, name)) is not int:
                raise _transcript_argument(
                    f"agent transcript {name} must be an integer",
                    name,
                    "avui.widgets.AgentTranscriptConfig",
                )
        if not 1 <= self.capacity <= _MAX_TRANSCRIPT_BLOCKS:
            raise _transcript_argument(
                "agent transcript capacity must be in [1, 100000]",
                "capacity",
                "avui.widgets.AgentTranscriptConfig",
                context={"minimum": 1, "maximum": _MAX_TRANSCRIPT_BLOCKS},
            )
        if (
            not len(_TRUNCATED_MARKER.encode())
            < self.max_block_bytes
            <= _MAX_TRANSCRIPT_BYTES
        ):
            raise _transcript_argument(
                "agent transcript max_block_bytes is outside its bounded range",
                "max_block_bytes",
                "avui.widgets.AgentTranscriptConfig",
                context={
                    "minimum_exclusive": len(_TRUNCATED_MARKER.encode()),
                    "maximum": _MAX_TRANSCRIPT_BYTES,
                },
            )
        if not self.max_block_bytes <= self.max_total_bytes <= _MAX_TRANSCRIPT_BYTES:
            raise _transcript_argument(
                "agent transcript max_total_bytes must contain one block and stay bounded",
                "max_total_bytes",
                "avui.widgets.AgentTranscriptConfig",
                context={
                    "minimum": self.max_block_bytes,
                    "maximum": _MAX_TRANSCRIPT_BYTES,
                },
            )
        if not 1 <= self.max_total_lines <= _MAX_TRANSCRIPT_LINES:
            raise _transcript_argument(
                "agent transcript max_total_lines must be in [1, 1000000]",
                "max_total_lines",
                "avui.widgets.AgentTranscriptConfig",
                context={"minimum": 1, "maximum": _MAX_TRANSCRIPT_LINES},
            )
        if type(self.persist_content) is not bool:
            raise _transcript_argument(
                "agent transcript persist_content must be a boolean",
                "persist_content",
                "avui.widgets.AgentTranscriptConfig",
            )


@dataclass(frozen=True, slots=True)
class TranscriptBlock:
    id: int
    role: TranscriptRole
    content: str
    timestamp_ms: int
    status: TranscriptStatus = TranscriptStatus.COMPLETE
    collapsed: bool = False
    truncated: bool = False
    tool_name: str = ""
    call_id: str = ""
    trace_id: str = ""
    error_digest: str = ""
    gap_from: int | None = None
    gap_to: int | None = None
    content_available: bool = True
    speaker: "TranscriptSpeaker | None" = None


class TranscriptChangeKind(str, Enum):
    RESET = "reset"
    BLOCK_APPENDED = "block-appended"
    HEADER_UPDATED = "header-updated"
    BODY_UPDATED = "body-updated"
    CHUNK_APPENDED = "chunk-appended"


@dataclass(frozen=True, slots=True)
class TranscriptChange:
    kind: TranscriptChangeKind = TranscriptChangeKind.RESET
    block_id: int = 0
    appended_text: str = ""
    evicted_block_ids: tuple[int, ...] = ()


TranscriptObserver = Callable[[TranscriptChange], None]


def _line_count(value: str) -> int:
    return value.count("\n") + 1


def _metadata(
    value: str,
    maximum: int,
    name: str,
    *,
    allow_empty: bool = True,
    parameter: str | None = None,
    source: str = "avui.widgets.AgentTranscriptModel",
) -> str:
    selected_parameter = parameter or name
    if not isinstance(value, str):
        raise _transcript_argument(
            f"{name} must be a string", selected_parameter, source
        )
    safe = sanitize(value).replace("\n", " ")
    size = len(safe.encode())
    if (not allow_empty and not safe) or size > maximum:
        span = "0.." if allow_empty else "1.."
        raise _transcript_argument(
            f"{name} must be {span}{maximum} bytes",
            selected_parameter,
            source,
            context={"maximum_bytes": maximum, "allow_empty": allow_empty},
        )
    return safe


@dataclass(frozen=True, slots=True)
class TranscriptSpeaker:
    """Frozen, sanitized, display-only speaker attribution (AVUI-AGT-026)."""

    speaker_id: str
    label: str
    kind: SpeakerKind
    generation: int | None = None

    def __post_init__(self) -> None:
        source = "avui.widgets.TranscriptSpeaker"
        if not isinstance(self.kind, SpeakerKind):
            raise _transcript_argument(
                "transcript speaker kind must be SpeakerKind",
                "kind",
                source,
            )
        if self.generation is not None and (
            type(self.generation) is not int
            or not 0 <= self.generation <= _MAX_UINT64
        ):
            raise _transcript_argument(
                "transcript speaker generation must be an unsigned 64-bit integer",
                "generation",
                source,
                context={"minimum": 0, "maximum": _MAX_UINT64},
            )
        speaker_id = _metadata(
            self.speaker_id,
            256,
            "transcript speaker ID",
            allow_empty=False,
            parameter="speaker_id",
            source=source,
        )
        label = _metadata(
            self.label,
            128,
            "transcript speaker label",
            allow_empty=False,
            parameter="label",
            source=source,
        )
        object.__setattr__(self, "speaker_id", speaker_id)
        object.__setattr__(self, "label", label)


class AgentTranscriptModel:
    """Append-only, block-bounded transcript with drop-oldest retention."""

    def __init__(self, config: AgentTranscriptConfig | None = None) -> None:
        self._config = config or AgentTranscriptConfig()
        if not isinstance(self._config, AgentTranscriptConfig):
            raise _transcript_argument(
                "agent transcript config must be typed",
                "config",
                "avui.widgets.AgentTranscriptModel",
            )
        self._blocks: deque[TranscriptBlock] = deque()
        self._retained_bytes = 0
        self._retained_lines = 0
        self._next_block_id = 1
        self._revision = 0
        self._dropped_blocks = 0
        self._dropped_bytes = 0
        self._truncated_blocks = 0
        self._sequence_gaps = 0
        self._missing_sequences = 0
        self._next_observer_id = 1
        self._observers: list[tuple[int, TranscriptObserver]] = []

    @property
    def config(self) -> AgentTranscriptConfig:
        return self._config

    @property
    def blocks(self) -> tuple[TranscriptBlock, ...]:
        return tuple(self._blocks)

    @property
    def size(self) -> int:
        return len(self._blocks)

    @property
    def empty(self) -> bool:
        return not self._blocks

    @property
    def revision(self) -> int:
        return self._revision

    @property
    def dropped_blocks(self) -> int:
        return self._dropped_blocks

    @property
    def dropped_bytes(self) -> int:
        return self._dropped_bytes

    @property
    def truncated_blocks(self) -> int:
        return self._truncated_blocks

    @property
    def sequence_gaps(self) -> int:
        return self._sequence_gaps

    @property
    def missing_sequences(self) -> int:
        return self._missing_sequences

    @property
    def retained_bytes(self) -> int:
        return self._retained_bytes

    @property
    def retained_lines(self) -> int:
        return self._retained_lines

    def block(self, block_id: int) -> TranscriptBlock | None:
        return next((item for item in self._blocks if item.id == block_id), None)

    @staticmethod
    def _legal_status(role: TranscriptRole, status: TranscriptStatus) -> bool:
        if status is TranscriptStatus.INTERRUPTED_GAP:
            return role is TranscriptRole.SYSTEM
        if status is TranscriptStatus.STREAMING:
            return role in {TranscriptRole.ASSISTANT, TranscriptRole.TOOL}
        return True

    @staticmethod
    def _legal_transition(previous: TranscriptStatus, status: TranscriptStatus) -> bool:
        if previous is status:
            return True
        if previous is TranscriptStatus.PENDING:
            return status in {
                TranscriptStatus.STREAMING,
                TranscriptStatus.COMPLETE,
                TranscriptStatus.FAILED,
                TranscriptStatus.CANCELLED,
            }
        if previous is TranscriptStatus.STREAMING:
            return status in {
                TranscriptStatus.COMPLETE,
                TranscriptStatus.FAILED,
                TranscriptStatus.CANCELLED,
            }
        return False

    def _bounded_safe_content(self, safe: str) -> tuple[str, bool]:
        if (
            len(safe.encode()) <= self._config.max_block_bytes
            and _line_count(safe) <= self._config.max_total_lines
        ):
            return safe, False
        budget = self._config.max_block_bytes - len(_TRUNCATED_MARKER.encode())
        output: list[str] = []
        used = 0
        lines = 1
        for cluster in graphemes(safe):
            width = len(cluster.encode())
            if (
                cluster == "\n" and lines >= self._config.max_total_lines
            ) or used + width > budget:
                break
            output.append(cluster)
            used += width
            if cluster == "\n":
                lines += 1
        return "".join(output) + _TRUNCATED_MARKER, True

    def _bounded_content(self, value: str) -> tuple[str, bool]:
        if not isinstance(value, str):
            raise _transcript_argument(
                "agent transcript content must be a string",
                "content",
                "avui.widgets.AgentTranscriptModel.append_block",
            )
        return self._bounded_safe_content(sanitize(value))

    def _next_id(self) -> int:
        if self._next_block_id >= _MAX_UINT64:
            raise OverflowError("agent transcript block ID space exhausted")
        selected = self._next_block_id
        self._next_block_id += 1
        return selected

    def _bump_revision(self) -> None:
        if self._revision >= _MAX_UINT64:
            raise OverflowError("agent transcript revision exhausted")
        self._revision += 1

    def _replace_block(self, block: TranscriptBlock) -> None:
        for index, candidate in enumerate(self._blocks):
            if candidate.id == block.id:
                self._blocks[index] = block
                return
        raise LookupError("agent transcript block disappeared")

    def _enforce_retention(self) -> tuple[int, ...]:
        evicted: list[int] = []
        while len(self._blocks) > 1 and (
            len(self._blocks) > self._config.capacity
            or self._retained_bytes > self._config.max_total_bytes
            or self._retained_lines > self._config.max_total_lines
        ):
            selected = self._blocks.popleft()
            evicted.append(selected.id)
            selected_bytes = (
                len(selected.content.encode()) if selected.content_available else 0
            )
            selected_lines = (
                _line_count(selected.content) if selected.content_available else 0
            )
            self._retained_bytes -= selected_bytes
            self._retained_lines -= selected_lines
            self._dropped_blocks += 1
            self._dropped_bytes += selected_bytes
        return tuple(evicted)

    def _notify(self, change: TranscriptChange) -> None:
        for _observer_id, observer in tuple(self._observers):
            observer(change)

    def append_block(
        self,
        role: TranscriptRole,
        content: str,
        timestamp_ms: int,
        status: TranscriptStatus = TranscriptStatus.COMPLETE,
        tool_name: str = "",
        call_id: str = "",
        error_digest: str = "",
        trace_id: str = "",
        speaker: TranscriptSpeaker | None = None,
    ) -> int:
        if not isinstance(role, TranscriptRole) or not isinstance(
            status, TranscriptStatus
        ):
            parameter = "role" if not isinstance(role, TranscriptRole) else "status"
            raise _transcript_argument(
                "agent transcript role and status must be typed",
                parameter,
                "avui.widgets.AgentTranscriptModel.append_block",
            )
        if speaker is not None and not isinstance(speaker, TranscriptSpeaker):
            raise _transcript_argument(
                "agent transcript speaker must be TranscriptSpeaker",
                "speaker",
                "avui.widgets.AgentTranscriptModel.append_block",
            )
        if type(timestamp_ms) is not int or timestamp_ms < 0:
            raise _transcript_argument(
                "agent transcript timestamp must be a non-negative integer",
                "timestamp_ms",
                "avui.widgets.AgentTranscriptModel.append_block",
                context={"minimum": 0},
            )
        if not self._legal_status(role, status):
            raise _transcript_argument(
                "agent transcript role/status combination is invalid",
                "status",
                "avui.widgets.AgentTranscriptModel.append_block",
                context={"role": role.value, "status": status.value},
            )
        if status is TranscriptStatus.INTERRUPTED_GAP:
            raise _transcript_argument(
                "interrupted-gap blocks must be created by append_gap",
                "status",
                "avui.widgets.AgentTranscriptModel.append_block",
            )
        if role is TranscriptRole.TOOL:
            tool_name = _metadata(
                tool_name,
                256,
                "tool name",
                allow_empty=False,
                parameter="tool_name",
                source="avui.widgets.AgentTranscriptModel.append_block",
            )
            call_id = _metadata(
                call_id,
                256,
                "tool call ID",
                allow_empty=False,
                parameter="call_id",
                source="avui.widgets.AgentTranscriptModel.append_block",
            )
            trace_id = _metadata(
                trace_id,
                256,
                "tool trace ID",
                parameter="trace_id",
                source="avui.widgets.AgentTranscriptModel.append_block",
            )
        elif tool_name or call_id or trace_id:
            raise _transcript_argument(
                "only tool transcript blocks may carry tool metadata",
                "tool_name/call_id/trace_id",
                "avui.widgets.AgentTranscriptModel.append_block",
            )
        error_digest = _metadata(
            error_digest,
            _MAX_METADATA_BYTES,
            "transcript error digest",
            parameter="error_digest",
            source="avui.widgets.AgentTranscriptModel.append_block",
        )
        bounded, truncated = self._bounded_content(content)
        block_id = self._next_id()
        block = TranscriptBlock(
            block_id,
            role,
            bounded,
            timestamp_ms,
            status,
            truncated=truncated,
            tool_name=tool_name,
            call_id=call_id,
            trace_id=trace_id,
            error_digest=error_digest,
            speaker=speaker,
        )
        self._blocks.append(block)
        self._retained_bytes += len(bounded.encode())
        self._retained_lines += _line_count(bounded)
        self._truncated_blocks += int(truncated)
        evicted = self._enforce_retention()
        self._bump_revision()
        self._notify(
            TranscriptChange(
                TranscriptChangeKind.BLOCK_APPENDED, block_id, evicted_block_ids=evicted
            )
        )
        return block_id

    def append_gap(
        self, from_sequence: int, to_sequence: int, timestamp_ms: int
    ) -> int:
        if type(from_sequence) is not int or type(to_sequence) is not int:
            parameter = (
                "from_sequence" if type(from_sequence) is not int else "to_sequence"
            )
            raise _transcript_argument(
                "agent transcript gap bounds must be integers",
                parameter,
                "avui.widgets.AgentTranscriptModel.append_gap",
            )
        if (
            from_sequence < 0
            or to_sequence < from_sequence
            or to_sequence > _MAX_UINT64
        ):
            raise _transcript_argument(
                "agent transcript gap range must be ordered unsigned 64-bit values",
                "from_sequence/to_sequence",
                "avui.widgets.AgentTranscriptModel.append_gap",
                context={"minimum": 0, "maximum": _MAX_UINT64},
            )
        if type(timestamp_ms) is not int or timestamp_ms < 0:
            raise _transcript_argument(
                "agent transcript timestamp must be a non-negative integer",
                "timestamp_ms",
                "avui.widgets.AgentTranscriptModel.append_gap",
                context={"minimum": 0},
            )
        missing = to_sequence - from_sequence + 1
        if (
            self._sequence_gaps >= _MAX_UINT64
            or self._missing_sequences + missing > _MAX_UINT64
        ):
            raise OverflowError("agent transcript gap counters exhausted")
        bounded, truncated = self._bounded_content(
            f"messages lost here (sequence {from_sequence}..{to_sequence})"
        )
        block_id = self._next_id()
        block = TranscriptBlock(
            block_id,
            TranscriptRole.SYSTEM,
            bounded,
            timestamp_ms,
            TranscriptStatus.INTERRUPTED_GAP,
            truncated=truncated,
            gap_from=from_sequence,
            gap_to=to_sequence,
        )
        self._blocks.append(block)
        self._retained_bytes += len(bounded.encode())
        self._retained_lines += _line_count(bounded)
        self._truncated_blocks += int(truncated)
        self._sequence_gaps += 1
        self._missing_sequences += missing
        evicted = self._enforce_retention()
        self._bump_revision()
        self._notify(
            TranscriptChange(
                TranscriptChangeKind.BLOCK_APPENDED, block_id, evicted_block_ids=evicted
            )
        )
        return block_id

    def append_chunk(self, block_id: int, chunk: str) -> bool:
        selected = self.block(block_id)
        if not isinstance(chunk, str):
            raise _transcript_argument(
                "agent transcript chunk must be a string",
                "chunk",
                "avui.widgets.AgentTranscriptModel.append_chunk",
            )
        if (
            selected is None
            or selected is not self._blocks[-1]
            or selected.status is not TranscriptStatus.STREAMING
            or selected.truncated
        ):
            return False
        bounded, truncated = self._bounded_safe_content(
            selected.content + sanitize(chunk)
        )
        if bounded == selected.content:
            return False
        previous_bytes = len(selected.content.encode())
        self._retained_bytes -= previous_bytes
        self._retained_lines -= _line_count(selected.content)
        updated = replace(selected, content=bounded, truncated=truncated)
        self._replace_block(updated)
        self._retained_bytes += len(bounded.encode())
        self._retained_lines += _line_count(bounded)
        if truncated:
            self._truncated_blocks += 1
        evicted = self._enforce_retention()
        appended = (
            bounded[len(selected.content) :]
            if bounded.startswith(selected.content)
            else ""
        )
        self._bump_revision()
        self._notify(
            TranscriptChange(
                TranscriptChangeKind.CHUNK_APPENDED, block_id, appended, evicted
            )
        )
        return True

    def set_status(
        self,
        block_id: int,
        status: TranscriptStatus,
        error_digest: str = "",
    ) -> bool:
        if not isinstance(status, TranscriptStatus):
            raise _transcript_argument(
                "agent transcript status must be typed",
                "status",
                "avui.widgets.AgentTranscriptModel.set_status",
            )
        selected = self.block(block_id)
        if (
            selected is None
            or not self._legal_transition(selected.status, status)
            or not self._legal_status(selected.role, status)
        ):
            return False
        error_digest = _metadata(
            error_digest,
            _MAX_METADATA_BYTES,
            "transcript error digest",
            parameter="error_digest",
            source="avui.widgets.AgentTranscriptModel.set_status",
        )
        if selected.status is status and selected.error_digest == error_digest:
            return False
        self._replace_block(replace(selected, status=status, error_digest=error_digest))
        self._bump_revision()
        self._notify(TranscriptChange(TranscriptChangeKind.HEADER_UPDATED, block_id))
        return True

    def mark_cancelled(self, block_id: int) -> bool:
        return self.set_status(block_id, TranscriptStatus.CANCELLED)

    def set_collapsed(self, block_id: int, collapsed: bool) -> bool:
        if type(collapsed) is not bool:
            raise _transcript_argument(
                "agent transcript collapsed flag must be a boolean",
                "collapsed",
                "avui.widgets.AgentTranscriptModel.set_collapsed",
            )
        selected = self.block(block_id)
        if selected is None or selected.collapsed is collapsed:
            return False
        self._replace_block(replace(selected, collapsed=collapsed))
        self._bump_revision()
        self._notify(TranscriptChange(TranscriptChangeKind.BODY_UPDATED, block_id))
        return True

    def toggle_collapsed(self, block_id: int) -> bool:
        selected = self.block(block_id)
        return selected is not None and self.set_collapsed(
            block_id, not selected.collapsed
        )

    def clear(self) -> None:
        if not self._blocks:
            return
        self._blocks.clear()
        self._retained_bytes = 0
        self._retained_lines = 0
        self._bump_revision()
        self._notify(TranscriptChange())

    def add_observer(self, observer: TranscriptObserver) -> int:
        if not callable(observer):
            raise _transcript_argument(
                "agent transcript observer must be callable",
                "observer",
                "avui.widgets.AgentTranscriptModel.add_observer",
            )
        if self._next_observer_id >= _MAX_UINT64:
            raise OverflowError("agent transcript observer ID exhausted")
        observer_id = self._next_observer_id
        self._next_observer_id += 1
        self._observers.append((observer_id, observer))
        return observer_id

    def remove_observer(self, observer_id: int) -> bool:
        for index, (candidate, _observer) in enumerate(self._observers):
            if candidate == observer_id:
                del self._observers[index]
                return True
        return False

    def inspect(self) -> dict[str, Any]:
        return {
            "capacity": self._config.capacity,
            "size": self.size,
            "revision": self._revision,
            "retained_bytes": self._retained_bytes,
            "retained_lines": self._retained_lines,
            "dropped_blocks": self._dropped_blocks,
            "dropped_bytes": self._dropped_bytes,
            "truncated_blocks": self._truncated_blocks,
            "sequence_gaps": self._sequence_gaps,
            "missing_sequences": self._missing_sequences,
            "blocks": [
                {
                    "id": item.id,
                    "role": item.role.value,
                    "content": item.content,
                    "timestamp_ms": item.timestamp_ms,
                    "status": item.status.value,
                    "collapsed": item.collapsed,
                    "truncated": item.truncated,
                    "tool_name": item.tool_name,
                    "call_id": item.call_id,
                    "trace_id": item.trace_id,
                    "error_digest": item.error_digest,
                    "gap_from": item.gap_from,
                    "gap_to": item.gap_to,
                    "content_available": item.content_available,
                    "speaker": None
                    if item.speaker is None
                    else {
                        "speaker_id": item.speaker.speaker_id,
                        "label": item.speaker.label,
                        "kind": item.speaker.kind.value,
                        "generation": item.speaker.generation,
                    },
                }
                for item in self._blocks
            ],
        }

    def persistence_metadata(self) -> dict[str, object]:
        """Return the bounded, content-free resumable transcript projection."""

        roles = {role.value: 0 for role in TranscriptRole}
        blocks: list[dict[str, object]] = []
        for block in self._blocks:
            roles[block.role.value] += 1
            blocks.append(
                {
                    "id": block.id,
                    "role": block.role.value,
                    "timestamp_ms": block.timestamp_ms,
                    "status": block.status.value,
                    "collapsed": block.collapsed,
                    "truncated": block.truncated,
                    "tool_name": block.tool_name,
                    "call_id": block.call_id,
                    "trace_id": block.trace_id,
                    "error_digest": block.error_digest,
                    "gap_from": block.gap_from,
                    "gap_to": block.gap_to,
                    "content_available": block.content_available,
                }
            )
        return {
            "block_count": len(blocks),
            "roles": roles,
            "dropped_blocks": self._dropped_blocks,
            "dropped_bytes": self._dropped_bytes,
            "truncated_blocks": self._truncated_blocks,
            "sequence_gaps": self._sequence_gaps,
            "missing_sequences": self._missing_sequences,
            "blocks": blocks,
        }

    def persistence_content(self) -> list[dict[str, object]]:
        """Return only available block text for the sensitive opt-in field."""

        output: list[dict[str, object]] = []
        for block in self._blocks:
            if not block.content_available:
                continue
            item: dict[str, object] = {"id": block.id, "text": block.content}
            if block.speaker is not None:
                item["speaker"] = {
                    "speaker_id": block.speaker.speaker_id,
                    "label": block.speaker.label,
                    "kind": block.speaker.kind.value,
                    "generation": block.speaker.generation,
                }
            output.append(item)
        return output

    def restore_persistence(
        self,
        metadata: object,
        content: object | None = None,
    ) -> None:
        """Atomically restore metadata and optional text without inventing gaps."""

        source = "avui.widgets.AgentTranscriptModel.restore_persistence"

        def invalid(
            message: str,
            parameter: str,
            *,
            context: Mapping[str, object] | None = None,
        ) -> ArgumentError:
            return _transcript_argument(message, parameter, source, context=context)

        metadata_keys = {
            "block_count",
            "roles",
            "dropped_blocks",
            "dropped_bytes",
            "truncated_blocks",
            "sequence_gaps",
            "missing_sequences",
            "blocks",
        }
        if not isinstance(metadata, dict) or set(metadata) != metadata_keys:
            raise invalid(
                "agent transcript persistence metadata has invalid shape", "metadata"
            )

        def unsigned(value: object, name: str) -> int:
            if type(value) is not int or not 0 <= value <= _MAX_UINT64:
                raise invalid(
                    f"agent transcript persistence {name} is invalid",
                    name,
                    context={"minimum": 0, "maximum": _MAX_UINT64},
                )
            return value

        raw_blocks = metadata["blocks"]
        if not isinstance(raw_blocks, list) or len(raw_blocks) > self._config.capacity:
            raise invalid(
                "agent transcript persistence blocks exceed the bound",
                "metadata.blocks",
                context={"maximum_items": self._config.capacity},
            )
        if unsigned(metadata["block_count"], "block_count") != len(raw_blocks):
            raise invalid(
                "agent transcript persistence block_count does not match",
                "metadata.block_count",
            )

        contents: dict[int, str] = {}
        speakers: dict[int, TranscriptSpeaker] = {}
        if content is not None:
            if not isinstance(content, list) or len(content) > self._config.capacity:
                raise invalid(
                    "agent transcript persistence content has invalid shape",
                    "content",
                    context={"maximum_items": self._config.capacity},
                )
            speaker_keys = {"speaker_id", "label", "kind", "generation"}
            for item in content:
                if not isinstance(item, dict) or set(item) not in (
                    {"id", "text"},
                    {"id", "text", "speaker"},
                ):
                    raise invalid(
                        "agent transcript persistence content has invalid shape",
                        "content",
                    )
                block_id = unsigned(item["id"], "content id")
                text = item["text"]
                if not isinstance(text, str) or block_id in contents:
                    raise invalid(
                        "agent transcript persistence content has invalid entry",
                        "content",
                    )
                bounded, truncated = self._bounded_content(text)
                if truncated or bounded != text:
                    raise invalid(
                        "agent transcript persistence content exceeds current bounds",
                        "content",
                    )
                contents[block_id] = text
                raw_speaker = item.get("speaker")
                if raw_speaker is None:
                    continue
                if (
                    not isinstance(raw_speaker, dict)
                    or set(raw_speaker) != speaker_keys
                ):
                    raise invalid(
                        "agent transcript persistence content speaker has invalid shape",
                        "content.speaker",
                    )
                if not isinstance(raw_speaker["kind"], str):
                    raise invalid(
                        "agent transcript persistence content speaker kind is invalid",
                        "content.speaker.kind",
                    )
                try:
                    kind = SpeakerKind(raw_speaker["kind"])
                except (TypeError, ValueError) as error:
                    raise invalid(
                        "agent transcript persistence content speaker kind is invalid",
                        "content.speaker.kind",
                    ) from error
                generation = raw_speaker["generation"]
                if generation is not None and (
                    type(generation) is not int
                    or not 0 <= generation <= _MAX_UINT64
                ):
                    raise invalid(
                        "agent transcript persistence content speaker generation is invalid",
                        "content.speaker.generation",
                        context={"minimum": 0, "maximum": _MAX_UINT64},
                    )
                normalized_id = _metadata(
                    raw_speaker["speaker_id"],
                    256,
                    "transcript speaker ID",
                    allow_empty=False,
                    parameter="content.speaker.speaker_id",
                    source=source,
                )
                normalized_label = _metadata(
                    raw_speaker["label"],
                    128,
                    "transcript speaker label",
                    allow_empty=False,
                    parameter="content.speaker.label",
                    source=source,
                )
                if (
                    normalized_id != raw_speaker["speaker_id"]
                    or normalized_label != raw_speaker["label"]
                ):
                    raise invalid(
                        "agent transcript persistence content speaker is not sanitized",
                        "content.speaker",
                    )
                speakers[block_id] = TranscriptSpeaker(
                    normalized_id,
                    normalized_label,
                    kind,
                    generation,
                )

        block_keys = {
            "id",
            "role",
            "timestamp_ms",
            "status",
            "collapsed",
            "truncated",
            "tool_name",
            "call_id",
            "trace_id",
            "error_digest",
            "gap_from",
            "gap_to",
            "content_available",
        }
        restored: deque[TranscriptBlock] = deque()
        role_counts = {role.value: 0 for role in TranscriptRole}
        previous_id = 0
        retained_bytes = 0
        retained_lines = 0
        for item in raw_blocks:
            if not isinstance(item, dict) or set(item) != block_keys:
                raise invalid(
                    "agent transcript persistence block has invalid shape",
                    "metadata.blocks",
                )
            block_id = unsigned(item["id"], "block id")
            if block_id == 0 or block_id <= previous_id:
                raise invalid(
                    "agent transcript persistence block IDs must increase",
                    "metadata.blocks.id",
                )
            previous_id = block_id
            try:
                role = TranscriptRole(item["role"])
                status = TranscriptStatus(item["status"])
            except (TypeError, ValueError) as error:
                raise invalid(
                    "agent transcript persistence role/status is invalid",
                    "metadata.blocks.role/status",
                ) from error
            if not self._legal_status(role, status):
                raise invalid(
                    "agent transcript persistence role/status is invalid",
                    "metadata.blocks.role/status",
                )
            timestamp_ms = unsigned(item["timestamp_ms"], "timestamp")
            collapsed = item["collapsed"]
            truncated = item["truncated"]
            declared_available = item["content_available"]
            if any(
                type(value) is not bool
                for value in (collapsed, truncated, declared_available)
            ):
                raise invalid(
                    "agent transcript persistence flags must be booleans",
                    "metadata.blocks.collapsed/truncated/content_available",
                )
            strings: dict[str, str] = {}
            for key, maximum in (
                ("tool_name", 256),
                ("call_id", 256),
                ("trace_id", 256),
                ("error_digest", _MAX_METADATA_BYTES),
            ):
                value = item[key]
                if not isinstance(value, str):
                    raise invalid(
                        "agent transcript persistence metadata must be text",
                        f"metadata.blocks.{key}",
                    )
                normalized = _metadata(
                    value,
                    maximum,
                    key,
                    parameter=f"metadata.blocks.{key}",
                    source=source,
                )
                if normalized != value:
                    raise invalid(
                        "agent transcript persistence metadata is not sanitized",
                        f"metadata.blocks.{key}",
                    )
                strings[key] = value
            if role is TranscriptRole.TOOL:
                if not strings["tool_name"] or not strings["call_id"]:
                    raise invalid(
                        "agent transcript persistence tool metadata is incomplete",
                        "metadata.blocks.tool_name/call_id",
                    )
            elif strings["tool_name"] or strings["call_id"] or strings["trace_id"]:
                raise invalid(
                    "agent transcript persistence non-tool metadata is invalid",
                    "metadata.blocks.tool_name/call_id/trace_id",
                )
            gap_from = item["gap_from"]
            gap_to = item["gap_to"]
            if status is TranscriptStatus.INTERRUPTED_GAP:
                gap_from = unsigned(gap_from, "gap_from")
                gap_to = unsigned(gap_to, "gap_to")
                if gap_to < gap_from:
                    raise invalid(
                        "agent transcript persistence gap is unordered",
                        "metadata.blocks.gap_from/gap_to",
                    )
            elif gap_from is not None or gap_to is not None:
                raise invalid(
                    "agent transcript persistence non-gap block has gap bounds",
                    "metadata.blocks.gap_from/gap_to",
                )
            available = bool(declared_available and block_id in contents)
            text = contents.get(block_id, "") if available else ""
            retained_bytes += len(text.encode())
            retained_lines += _line_count(text) if available else 0
            restored.append(
                TranscriptBlock(
                    block_id,
                    role,
                    text,
                    timestamp_ms,
                    status,
                    collapsed,
                    truncated,
                    strings["tool_name"],
                    strings["call_id"],
                    strings["trace_id"],
                    strings["error_digest"],
                    gap_from,
                    gap_to,
                    available,
                    speakers.get(block_id) if available else None,
                )
            )
            role_counts[role.value] += 1
        if set(contents) - {block.id for block in restored}:
            raise invalid(
                "agent transcript persistence content has unknown IDs", "content.id"
            )
        if (
            retained_bytes > self._config.max_total_bytes
            or retained_lines > self._config.max_total_lines
        ):
            raise invalid(
                "agent transcript persistence content exceeds total bounds", "content"
            )
        roles = metadata["roles"]
        if roles != role_counts:
            raise invalid(
                "agent transcript persistence role histogram does not match",
                "metadata.roles",
            )

        counters = {
            name: unsigned(metadata[name], name)
            for name in (
                "dropped_blocks",
                "dropped_bytes",
                "truncated_blocks",
                "sequence_gaps",
                "missing_sequences",
            )
        }
        if previous_id >= _MAX_UINT64:
            raise invalid(
                "agent transcript persistence block ID space is exhausted",
                "metadata.blocks.id",
            )
        self._blocks = restored
        self._retained_bytes = retained_bytes
        self._retained_lines = retained_lines
        self._next_block_id = previous_id + 1
        self._dropped_blocks = counters["dropped_blocks"]
        self._dropped_bytes = counters["dropped_bytes"]
        self._truncated_blocks = counters["truncated_blocks"]
        self._sequence_gaps = counters["sequence_gaps"]
        self._missing_sequences = counters["missing_sequences"]
        self._bump_revision()
        self._notify(TranscriptChange())


class AgentTranscriptStream:
    """Frame-coalesced token stream that materializes gaps as transcript blocks."""

    def __init__(
        self,
        model: AgentTranscriptModel,
        role: TranscriptRole,
        timestamp_ms: int,
        tool_name: str = "",
        call_id: str = "",
        frame_ms: int = TokenStreamAdapter.DEFAULT_FRAME_MS,
        sequencer_config: StreamSequencerConfig | None = None,
        trace_id: str = "",
        speaker: TranscriptSpeaker | None = None,
    ) -> None:
        if not isinstance(model, AgentTranscriptModel):
            raise _transcript_argument(
                "agent transcript stream requires a transcript model",
                "model",
                "avui.widgets.AgentTranscriptStream",
            )
        if not isinstance(role, TranscriptRole) or role not in {
            TranscriptRole.ASSISTANT,
            TranscriptRole.TOOL,
        }:
            raise _transcript_argument(
                "agent transcript streams require assistant or tool role",
                "role",
                "avui.widgets.AgentTranscriptStream",
            )
        if speaker is not None and not isinstance(speaker, TranscriptSpeaker):
            raise _transcript_argument(
                "agent transcript speaker must be TranscriptSpeaker",
                "speaker",
                "avui.widgets.AgentTranscriptStream",
            )
        self._model = model
        self._role = role
        self._timestamp_ms = timestamp_ms
        self._tool_name = tool_name
        self._call_id = call_id
        self._trace_id = trace_id
        self._speaker = speaker
        self._tokens = TokenStreamAdapter(streaming_buffer(64), frame_ms)
        self._sequencer = StreamSequencer(sequencer_config)
        self._active_block_id = model.append_block(
            role,
            "",
            timestamp_ms,
            TranscriptStatus.STREAMING,
            tool_name,
            call_id,
            trace_id=trace_id,
            speaker=speaker,
        )
        self._finished = False

    @property
    def active_block_id(self) -> int:
        return self._active_block_id

    @property
    def batches(self) -> int:
        return self._tokens.batches

    @property
    def sequencer(self) -> StreamSequencer:
        return self._sequencer

    @property
    def finished(self) -> bool:
        return self._finished

    def _drain_batches(self) -> None:
        while not self._tokens.buffer.empty:
            record = self._tokens.buffer.front.record
            self._tokens.buffer.consume_oldest(1)
            chunk = record.get("text") if isinstance(record, dict) else None
            if isinstance(chunk, str):
                self._model.append_chunk(self._active_block_id, chunk)

    def _split_for_gap(self, marker: dict[str, Any], now_ms: int) -> None:
        self._tokens.finish(now_ms)
        self._drain_batches()
        self._model.set_status(self._active_block_id, TranscriptStatus.COMPLETE)
        self._model.append_gap(marker["from"], marker["to"], self._timestamp_ms)
        self._active_block_id = self._model.append_block(
            self._role,
            "",
            self._timestamp_ms,
            TranscriptStatus.STREAMING,
            self._tool_name,
            self._call_id,
            trace_id=self._trace_id,
            speaker=self._speaker,
        )

    def _process(self, records: list[dict[str, Any]], now_ms: int) -> None:
        for record in records:
            if is_gap_marker(record):
                self._split_for_gap(record, now_ms)
                continue
            chunk = record.get("text")
            if not isinstance(chunk, str):
                raise _transcript_argument(
                    "agent transcript token stream record lacks text",
                    "chunk",
                    "avui.widgets.AgentTranscriptStream.feed",
                )
            self._tokens.feed(chunk, now_ms)
            self._drain_batches()

    def feed(self, chunk: str, sequence: int, now_ms: int) -> None:
        if self._finished:
            raise WidgetError(
                "cannot feed a finished agent transcript stream",
                code="runtime.transcript_stream_closed",
                context={"block_id": self._active_block_id, "operation": "feed"},
                remediation="Create a new transcript stream for additional tokens.",
            )
        self._process(self._sequencer.observe(sequence, {"text": chunk}), now_ms)

    def flush_due(self, now_ms: int) -> bool:
        if self._finished:
            return False
        flushed = self._tokens.flush_due(now_ms)
        self._drain_batches()
        return flushed

    def finish(
        self,
        now_ms: int,
        status: TranscriptStatus = TranscriptStatus.COMPLETE,
        error_digest: str = "",
    ) -> None:
        if self._finished:
            return
        if status not in {
            TranscriptStatus.COMPLETE,
            TranscriptStatus.FAILED,
            TranscriptStatus.CANCELLED,
        }:
            raise _transcript_argument(
                "agent transcript stream final status must be terminal",
                "status",
                "avui.widgets.AgentTranscriptStream.finish",
            )
        self._process(self._sequencer.finish(), now_ms)
        self._tokens.finish(now_ms)
        self._drain_batches()
        if not self._model.set_status(self._active_block_id, status, error_digest):
            raise WidgetError(
                "agent transcript stream could not finalize its active block",
                code="runtime.transcript_finalize_failed",
                context={
                    "block_id": self._active_block_id,
                    "status": status.value,
                },
                remediation="Verify that the active transcript block still exists before finalizing.",
            )
        self._finished = True

    def cancel(self, now_ms: int) -> None:
        self.finish(now_ms, TranscriptStatus.CANCELLED)


def _normalize_timestamp_mode(value: str) -> str:
    try:
        TranscriptTimestampMode(value)
    except ValueError as error:
        raise PropertyError(
            "agent-transcript.timestamp_mode: expected absolute or relative"
        ) from error
    return value


def _transcript_widget_config(config: WidgetConfig) -> WidgetConfig:
    return replace(
        config,
        type_name="AgentTranscript"
        if config.type_name == "Widget"
        else config.type_name,
        style_role=config.style_role or "agent-transcript",
        focusable=True,
    )


class AgentTranscript(TextView):
    """Selectable/searchable transcript projection over :class:`AgentTranscriptModel`."""

    def __init__(
        self,
        config: WidgetConfig,
        model: AgentTranscriptModel | None = None,
        model_config: AgentTranscriptConfig | None = None,
    ) -> None:
        if model is not None and model_config is not None:
            raise _transcript_argument(
                "provide a transcript model or model_config, not both",
                "model/model_config",
                "avui.widgets.AgentTranscript",
            )
        if model is not None and not isinstance(model, AgentTranscriptModel):
            raise _transcript_argument(
                "agent transcript model must be typed",
                "model",
                "avui.widgets.AgentTranscript",
            )
        self._model = model or AgentTranscriptModel(model_config)
        projection = TextBuffer(
            TextBufferConfig(
                max_lines=self._model.config.capacity
                + self._model.config.max_total_lines
                + 1,
                max_line_bytes=self._model.config.max_block_bytes + _MAX_METADATA_BYTES,
            )
        )
        super().__init__(_transcript_widget_config(config), projection)
        self._timestamp_mode = Property(
            self.properties,
            "timestamp_mode",
            PropertyDeclaration(
                str,
                TranscriptTimestampMode.ABSOLUTE.value,
                normalize=_normalize_timestamp_mode,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._persist_content = Property(
            self.properties,
            "persist_content",
            PropertyDeclaration(
                bool,
                self._model.config.persist_content,
                invalidation=InvalidationClass.SEMANTICS,
                config_eligible=True,
            ),
        )
        self._header_lines: dict[int, int] = {}
        self._header_parts: dict[int, tuple[TranscriptRole, TranscriptStatus]] = {}
        self._speaker_labels: dict[int, str] = {}
        self._speaker_label_counts: dict[str, int] = {}
        self._duplicate_speaker_labels: set[str] = set()
        self._transcript_command_handlers: list[int] = []
        self._persist_content_audited = False
        self._persist_content_audit_sequence = 0
        self._timestamp_mode.add_observer(lambda _old, _new: self._update_all_headers())
        self._persist_content.add_observer(self._persist_content_changed)
        owner = weakref.ref(self)

        def model_changed(change: TranscriptChange) -> None:
            selected = owner()
            if selected is not None:
                selected._note_model_change(change)

        self._model_observer = self._model.add_observer(model_changed)
        self._model_finalizer = weakref.finalize(
            self, self._model.remove_observer, self._model_observer
        )
        self._rebuild_projection()
        self.set_follow(True)
        self.declare_persistence_field(
            PersistenceField("timestamp_mode", "string", "absolute", Sensitivity.PUBLIC)
        )

    @property
    def model(self) -> AgentTranscriptModel:
        return self._model

    @property
    def timestamp_mode(self) -> TranscriptTimestampMode:
        return TranscriptTimestampMode(self._timestamp_mode.get())

    def set_timestamp_mode(self, mode: TranscriptTimestampMode) -> bool:
        if not isinstance(mode, TranscriptTimestampMode):
            raise self._public_argument_failure(
                "set_timestamp_mode",
                "mode",
                "agent transcript timestamp mode must be typed",
            )
        return self._timestamp_mode.set(mode.value)

    @property
    def persist_content(self) -> bool:
        return self._persist_content.get()

    def set_persist_content(self, enabled: bool) -> bool:
        if type(enabled) is not bool:
            raise self._public_argument_failure(
                "set_persist_content",
                "enabled",
                "agent transcript persist_content must be a boolean",
            )
        return self._persist_content.set(enabled)

    def viewport_state(self) -> dict[str, object]:
        """Return the session viewport anchored by transcript block identity."""

        top_index = self.buffer.find_line(self.scroll_line_id)
        anchor_block: int | None = None
        if top_index is not None:
            for block in self._model.blocks:
                line_id = self._header_lines.get(block.id)
                index = self.buffer.find_line(line_id) if line_id is not None else None
                if index is None or index > top_index:
                    break
                anchor_block = block.id
        return {"anchor_block": anchor_block, "following": self.following}

    def restore_viewport_state(self, state: object) -> None:
        """Restore a block anchor, clamping stale anchors to the newest block."""

        if not isinstance(state, dict) or set(state) != {
            "anchor_block",
            "following",
        }:
            raise self._public_argument_failure(
                "restore_viewport_state",
                "state",
                "agent transcript viewport has invalid shape",
            )
        anchor = state["anchor_block"]
        following = state["following"]
        if (anchor is not None and (type(anchor) is not int or anchor <= 0)) or type(
            following
        ) is not bool:
            raise self._public_argument_failure(
                "restore_viewport_state",
                "state",
                "agent transcript viewport has invalid values",
            )
        block_id = anchor if isinstance(anchor, int) else None
        if block_id not in self._header_lines:
            block_id = self._model.blocks[-1].id if self._model.blocks else None
        line_id = self._header_lines.get(block_id) if block_id is not None else None
        if line_id is not None:
            self.restore_persistence_field(
                "scroll_anchor", {"line_id": line_id, "wrap_row": 0}
            )
        self.set_follow(following)

    def _persist_content_changed(self, _old: bool, enabled: bool) -> None:
        if not enabled:
            self._persist_content_audited = False
            return
        self._audit_persist_content_enabled()

    def _audit_persist_content_enabled(self) -> None:
        owner = self.tree
        if owner is None or self._persist_content_audited:
            return
        self._persist_content_audit_sequence += 1
        owner.operator_audit.append(
            AuditEntry(
                "internal",
                "host",
                INTERNAL_AUDIT_IDENTITY,
                f"transcript-persistence-{self.identifier}-"
                f"{self._persist_content_audit_sequence}",
                "operation.invoke",
                "completed",
                {"persist_content": True},
                operation="transcript.persistence.enable",
                target=self.address,
            )
        )
        self._persist_content_audited = True

    @staticmethod
    def _render_timestamp(
        timestamp_ms: int, mode: TranscriptTimestampMode, origin_ms: int
    ) -> str:
        if mode is TranscriptTimestampMode.RELATIVE:
            return f"+{max(0, timestamp_ms - origin_ms)}ms"
        value = datetime.fromtimestamp(timestamp_ms / 1000, timezone.utc)
        return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def _render_header(self, block: TranscriptBlock) -> str:
        origin = (
            self._model.blocks[0].timestamp_ms
            if self._model.blocks
            else block.timestamp_ms
        )
        header = f"[{block.id}] {block.role.value}"
        if block.role is TranscriptRole.TOOL:
            header += f" {block.tool_name}#{block.call_id}"
            if block.trace_id:
                header += f" trace={block.trace_id}"
        if block.speaker is not None:
            display = block.speaker.label
            if block.speaker.label in self._duplicate_speaker_labels:
                display = f"{display}#{block.speaker.speaker_id[-4:]}"
            header += f" {speaker_kind_marker(block.speaker.kind)} {display}"
        header += f" [{block.status.value}] {self._render_timestamp(block.timestamp_ms, self.timestamp_mode, origin)}"
        if block.error_digest:
            header += f" — {block.error_digest}"
        return header

    @staticmethod
    def _render_body(block: TranscriptBlock) -> str:
        if not block.content_available:
            return "[content unavailable]"
        if not block.collapsed:
            return block.content
        return f"… collapsed ({len(block.content.encode())} bytes, {_line_count(block.content)} lines)"

    def _note_speaker_label(self, block_id: int, label: str) -> None:
        previous = self._speaker_labels.get(block_id)
        if previous == label:
            return
        if previous is not None:
            self._forget_speaker_label(block_id)
        self._speaker_labels[block_id] = label
        count = self._speaker_label_counts.get(label, 0) + 1
        self._speaker_label_counts[label] = count
        if count >= 2:
            self._duplicate_speaker_labels.add(label)

    def _forget_speaker_label(self, block_id: int) -> None:
        label = self._speaker_labels.pop(block_id, None)
        if label is None:
            return
        count = self._speaker_label_counts.get(label, 1) - 1
        if count:
            self._speaker_label_counts[label] = count
        else:
            del self._speaker_label_counts[label]
        if count < 2:
            self._duplicate_speaker_labels.discard(label)

    def _line_base_style(self, line_id: int) -> Style:
        # Only generated header lines have metadata. Message content cannot
        # masquerade as a header by repeating the textual prefix.
        parts = self._header_parts.get(line_id)
        base = super()._line_base_style(line_id)
        if parts is None:
            return base
        role, status = parts
        speaker = self.resolved_part_style(f"role-{role.value}")
        state = self.resolved_part_style(f"status-{status.value.lower()}")
        # Resolved parts include defaults. Inherit the speaker color when
        # the status changes only weight, or has no rule at all.
        return Style(
            state.fg if state.fg != base.fg else speaker.fg,
            state.bg if state.bg != base.bg else speaker.bg,
            speaker.attrs | state.attrs,
        )

    def _append_projection(self, block: TranscriptBlock) -> None:
        if self._header_lines or not self.buffer.empty:
            self.buffer.append_bytes("\n")
        header = self.buffer.back.id
        self._header_lines[block.id] = header
        self._header_parts[header] = (block.role, block.status)
        if block.speaker is not None:
            self._note_speaker_label(block.id, block.speaker.label)
        self.buffer.append_bytes(self._render_header(block))
        self.buffer.append_bytes("\n")
        self.buffer.append_bytes(self._render_body(block))

    def _rebuild_projection(self) -> None:
        self._header_lines.clear()
        self._header_parts.clear()
        self._speaker_labels.clear()
        self._speaker_label_counts.clear()
        self._duplicate_speaker_labels.clear()
        self.buffer.set_text("")
        for block in self._model.blocks:
            self._append_projection(block)

    def _update_header(self, block_id: int) -> None:
        selected = self._model.block(block_id)
        line_id = self._header_lines.get(block_id)
        if selected is None or line_id is None:
            return
        index = self.buffer.find_line(line_id)
        if index is None:
            self._rebuild_projection()
            return
        self._header_parts[line_id] = (selected.role, selected.status)
        self.buffer.replace(
            TextBufferPoint(line_id, 0),
            TextBufferPoint(line_id, grapheme_count(self.buffer.plain_line(index))),
            self._render_header(selected),
        )

    def _update_body(self, block_id: int) -> None:
        selected = self._model.block(block_id)
        line_id = self._header_lines.get(block_id)
        if selected is None or line_id is None:
            return
        header_index = self.buffer.find_line(line_id)
        if header_index is None:
            self._rebuild_projection()
            return
        blocks = self._model.blocks
        position = next(
            (index for index, block in enumerate(blocks) if block.id == block_id), None
        )
        end_index = self.buffer.size - 1
        if position is not None and position + 1 < len(blocks):
            next_line = self._header_lines.get(blocks[position + 1].id)
            next_index = (
                self.buffer.find_line(next_line) if next_line is not None else None
            )
            if next_index is not None and next_index > header_index:
                end_index = next_index - 1
        self.buffer.replace(
            TextBufferPoint(
                line_id, grapheme_count(self.buffer.plain_line(header_index))
            ),
            TextBufferPoint(
                self.buffer.line(end_index).id,
                grapheme_count(self.buffer.plain_line(end_index)),
            ),
            "\n" + self._render_body(selected),
        )

    def _apply_evictions(self, evicted: tuple[int, ...]) -> None:
        for block_id in evicted:
            removed = self._header_lines.pop(block_id, None)
            if removed is not None:
                self._header_parts.pop(removed, None)
            self._forget_speaker_label(block_id)
        if not evicted or self._model.empty:
            return
        for retained in self._model.blocks:
            line_id = self._header_lines.get(retained.id)
            index = self.buffer.find_line(line_id) if line_id is not None else None
            if index is not None:
                self.buffer.consume_front_lines(index)
                return
        self._header_lines.clear()
        self._header_parts.clear()
        self.buffer.set_text("")

    def _note_model_change(self, change: TranscriptChange) -> None:
        if change.kind is TranscriptChangeKind.RESET:
            self._rebuild_projection()
            return
        evicted_speaker = any(
            block_id in self._speaker_labels
            for block_id in change.evicted_block_ids
        )
        self._apply_evictions(change.evicted_block_ids)
        if change.evicted_block_ids and (
            self.timestamp_mode is TranscriptTimestampMode.RELATIVE
            or evicted_speaker
        ):
            self._update_all_headers()
        if change.kind is TranscriptChangeKind.BLOCK_APPENDED:
            if any(
                block.id != change.block_id and block.id not in self._header_lines
                for block in self._model.blocks
            ):
                self._rebuild_projection()
                return
            selected = self._model.block(change.block_id)
            if selected is None:
                return
            if selected.speaker is not None:
                self._note_speaker_label(selected.id, selected.speaker.label)
                if self._speaker_label_counts[selected.speaker.label] >= 2:
                    self._update_all_headers()
            self._append_projection(selected)
            return
        if change.kind is TranscriptChangeKind.HEADER_UPDATED:
            self._update_header(change.block_id)
        elif change.kind is TranscriptChangeKind.BODY_UPDATED:
            self._update_body(change.block_id)
        else:
            selected = self._model.block(change.block_id)
            if selected is None:
                return
            if (
                selected is self._model.blocks[-1]
                and not selected.collapsed
                and change.appended_text
            ):
                self.buffer.append_bytes(change.appended_text)
            else:
                self._update_body(change.block_id)

    def _update_all_headers(self) -> None:
        for block in self._model.blocks:
            self._update_header(block.id)

    @property
    def style_parts(self) -> tuple[str, ...]:
        return (
            *super().style_parts,
            "role-user",
            "role-assistant",
            "role-system",
            "role-tool",
            "status-pending",
            "status-streaming",
            "status-complete",
            "status-failed",
            "status-cancelled",
            "status-interrupted-gap",
            "collapsed",
            "speaker-owner",
            "speaker-persona",
            "speaker-delegated",
            "speaker-tool",
        )

    def _register_transcript_commands(self) -> None:
        if self._commands is None:
            return
        commands = self._commands
        if not commands.is_registered("transcript.block.toggle"):
            commands.register_command(
                "transcript.block.toggle",
                "Toggle transcript block",
                (ArgField("block_id", ArgKind.INTEGER, required=True),),
            )
        if not commands.is_registered("transcript.timestamps.toggle"):
            commands.register_command(
                "transcript.timestamps.toggle", "Toggle transcript timestamps"
            )
        owner = weakref.ref(self)

        def toggle_block(context: CommandContext) -> CommandResult:
            selected = owner()
            block_id = context.args.get("block_id")
            if (
                selected is None
                or type(block_id) is not int
                or not selected._model.toggle_collapsed(block_id)
            ):
                return CommandResult.failed("agent-transcript.toggle: unknown block")
            return CommandResult.completed()

        def toggle_timestamps(_context: CommandContext) -> CommandResult:
            selected = owner()
            if selected is None:
                return CommandResult.failed("agent transcript was destroyed")
            selected.set_timestamp_mode(
                TranscriptTimestampMode.RELATIVE
                if selected.timestamp_mode is TranscriptTimestampMode.ABSOLUTE
                else TranscriptTimestampMode.ABSOLUTE
            )
            return CommandResult.completed(
                {"timestamp_mode": selected.timestamp_mode.value}
            )

        self._transcript_command_handlers.extend(
            (
                commands.add_handler(
                    "transcript.block.toggle",
                    HandlerTier.WIDGET_LOCAL,
                    self.identifier,
                    None,
                    toggle_block,
                ),
                commands.add_handler(
                    "transcript.timestamps.toggle",
                    HandlerTier.WIDGET_LOCAL,
                    self.identifier,
                    None,
                    toggle_timestamps,
                ),
            )
        )

    def _detach_transcript_commands(self) -> None:
        commands = self._commands
        handlers = tuple(self._transcript_command_handlers)
        self._transcript_command_handlers.clear()
        errors: list[BaseException] = []
        if commands is not None:
            for handler in handlers:
                try:
                    commands.remove_handler(handler)
                except BaseException as error:
                    errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("agent transcript command detach failed", errors)

    def on_mount(self) -> None:
        super().on_mount()
        self._register_transcript_commands()
        if self.persist_content:
            self._audit_persist_content_enabled()

    def on_unmount(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_transcript_commands()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_unmount()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("agent transcript unmount failed", errors)

    def on_dispose(self) -> None:
        errors: list[BaseException] = []
        try:
            self._detach_transcript_commands()
        except BaseException as error:
            errors.append(error)
        model_finalizer = self._model_finalizer
        self._model_observer = 0
        try:
            if model_finalizer.alive:
                model_finalizer()
        except BaseException as error:
            errors.append(error)
        try:
            super().on_dispose()
        except BaseException as error:
            errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("agent transcript disposal failed", errors)

    def inspect(self) -> dict[str, Any]:
        output = super().inspect()
        transcript = self._model.inspect()
        transcript["timestamp_mode"] = self.timestamp_mode.value
        transcript["persist_content"] = self.persist_content
        transcript["viewport"] = self.viewport_state()
        output["agent_transcript"] = transcript
        output["accessibility"] = {
            "role": "log",
            "read_only": True,
            "blocks": [
                self._accessibility_block(block) for block in self._model.blocks
            ],
        }
        return output

    def _accessibility_block(self, block: TranscriptBlock) -> dict[str, object]:
        label = f"{block.role.value} {block.status.value}"
        record: dict[str, object] = {
            "role": "article",
            "label": label,
            "block_id": block.id,
            "content": self._render_body(block)
            if block.collapsed or not block.content_available
            else block.content,
            "content_available": block.content_available,
        }
        if block.speaker is not None:
            record["label"] = (
                f"{block.speaker.label} ({block.speaker.kind.value}) "
                f"{block.role.value} {block.status.value}"
            )
            record["speaker_id"] = block.speaker.speaker_id
        return record


__all__ = [
    "AgentTranscript",
    "AgentTranscriptConfig",
    "AgentTranscriptModel",
    "AgentTranscriptStream",
    "DEFAULT_TRANSCRIPT_BLOCK_BYTES",
    "DEFAULT_TRANSCRIPT_BLOCKS",
    "DEFAULT_TRANSCRIPT_TOTAL_BYTES",
    "DEFAULT_TRANSCRIPT_TOTAL_LINES",
    "SpeakerKind",
    "TranscriptBlock",
    "TranscriptChange",
    "TranscriptChangeKind",
    "TranscriptRole",
    "TranscriptSpeaker",
    "TranscriptStatus",
    "TranscriptTimestampMode",
    "speaker_kind_marker",
]
